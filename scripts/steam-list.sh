#!/usr/bin/env bash
set -euo pipefail

appid="$1"
addresses="${2:-}"
details="${3:-}"
url="${STEAM_API_URL:-https://api.steampowered.com/IGameServersService/GetServerList/v1/}"
cap="${STEAM_CAP:-10000}"
split_at="${STEAM_SPLIT_AT:-$((cap * 95 / 100))}"
mode="${STEAM_SPLIT_MODE:-}"
splits=('\noplayers\1' '\linux\1' '\secure\1' '\dedicated\1' '\password\1' '\full\1')
reply="$(mktemp)"
found="$(mktemp)"
found_details="$(mktemp)"
trap 'rm -f "${reply}" "${found}" "${found_details}"' EXIT
partial=false
got=0

fetch() {
	printf '%s' "${STEAM_API_KEY:?}" | curl -fsS --max-time 30 -A "Master-Server-List checker (+https://github.com/dgibbs64/Master-Server-List)" -G -o "${reply}" \
		--data-urlencode "key@-" --data-urlencode "filter=\\appid\\${appid}$1" --data-urlencode "limit=${cap}" "${url}" 2>/dev/null &&
		jq -e '.response | type == "object"' "${reply}" >/dev/null 2>&1
}

collect() {
	local filter="$1" depth="$2" returned sum
	local -i flags=${#splits[@]}
	if ! fetch "${filter}"; then
		((depth > 0)) || exit 1
		partial=true
		got=0
		return
	fi
	returned="$(jq '.response.servers // [] | length' "${reply}")"
	jq -r '.response.servers[]?.addr // empty' "${reply}" >>"${found}"
	jq -r '.response.servers[]? | select(.addr) | [.addr, ((.name // "") | gsub("[[:cntrl:]]"; " ") | gsub("^ +| +$"; "") | .[0:100]), (.max_players // "" | tostring), (.gameport // "" | tostring), ((.version // "") | tostring | gsub("[[:cntrl:]]"; "") | .[0:40])] | join("\t")' "${reply}" >>"${found_details}"
	got="${returned}"
	((returned >= split_at)) || return 0
	if ((depth > flags + 1)); then
		partial=true
		return
	fi
	if ((depth == flags + 1)); then
		collect_by "${filter}" $((depth + 1)) name_match '*' "$(common '.name // "" | ascii_downcase | .[0:1] | select(test("^[a-z0-9]$"))' "${returned}")"
		return
	fi
	local maps
	maps="$(common '.map // "" | select(test("^[^\\\\*]+$"))' "${returned}")"
	if ((depth < flags)); then
		collect "${filter}${splits[depth]}" $((depth + 1))
		sum="${got}"
		collect "${filter}\\nor\\1${splits[depth]}" $((depth + 1))
		sum=$((sum + got))
		if ((sum >= returned)); then
			got="${sum}"
			return
		fi
	fi
	if [[ "${mode}" == "flags" ]]; then
		partial=true
		return
	fi
	collect_by "${filter}" $((flags + 1)) map "" "${maps}"
}

common() {
	jq -r --argjson total "$2" "[.response.servers[]? | $1] | group_by(.) | map(select(length * 100 >= \$total) | .[0]) | .[]" "${reply}"
}

collect_by() {
	local filter="$1" depth="$2" key="$3" suffix="$4" values="$5" value rest="" count=0 sum=0
	if [[ -z "${values}" ]]; then
		partial=true
		return
	fi
	while IFS= read -r value; do
		collect "${filter}\\${key}\\${value}${suffix}" "${depth}"
		sum=$((sum + got))
		rest+="\\${key}\\${value}${suffix}"
		count=$((count + 1))
	done <<<"${values}"
	collect "${filter}\\nor\\${count}${rest}" "${depth}"
	sum=$((sum + got))
	got="${sum}"
}

collect "" 0
if [[ -n "${addresses}" ]]; then
	sort -u "${found}" >"${addresses}"
fi
if [[ -n "${details}" ]]; then
	sort -t $'\t' -k1,1 -u "${found_details}" >"${details}"
fi
sort -u "${found}" | grep -c . || true
[[ "${partial}" == false ]] || exit 3

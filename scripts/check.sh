#!/usr/bin/env bash
set -euo pipefail

file="${1:-servers.json}"
today="$(date -u +%F)"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
min_interval="${MASTER_MIN_INTERVAL:-10}"
retry_delay="${MASTER_RETRY_DELAY:-30}"
silent_limit=3
user_agent="Master-Server-List checker (+https://github.com/dgibbs64/Master-Server-List)"
workers="${MASTER_WORKERS:-16}"
recheck="${MASTER_RECHECK:-}"
page_gap="${MASTER_PAGE_GAP:-1}"
page_retry="${MASTER_PAGE_RETRY:-20}"
relay_url="${RELAY_URL:-https://ismygameserver.online}"
[[ "${workers}" =~ ^[1-9][0-9]{0,2}$ ]] || {
	echo "MASTER_WORKERS must be a whole number from 1 to 999" >&2
	exit 1
}
for value in "${min_interval}" "${retry_delay}"; do
	[[ "${value}" =~ ^[0-9]+$ && ${#value} -le 5 ]] || {
		echo "Probe intervals must be non-negative integer seconds" >&2
		exit 1
	}
done
min_interval=$((10#${min_interval}))
retry_delay=$((10#${retry_delay}))
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

resolves() {
	local addr
	addr="$(getent ahostsv4 "$1" | awk 'NR==1 {print $1}')" || true
	[[ -n "${addr}" && "${addr}" != "0.0.0.0" ]]
}

udp_query() {
	printf '%b' "$3" | timeout 8 nc -u -w 3 "$1" "$2" >"${reply}" 2>/dev/null || true
	[[ -s "${reply}" ]]
}

reply_bytes() {
	od -An -v -tu1 "${reply}" | tr -s ' \n' '\n' | sed '/^$/d'
}

int32le() {
	printf '\\x%02x\\x%02x\\x%02x\\x%02x' $(($1 & 255)) $((($1 >> 8) & 255)) $((($1 >> 16) & 255)) $((($1 >> 24) & 255))
}

count_packed() {
	reply_bytes | awk -v hlen="$1" '{ b[NR] = $1 } END {
		headers = 0
		for (i = 1; i + 3 <= NR; i++) if (b[i] == 255 && b[i + 1] == 255 && b[i + 2] == 255 && b[i + 3] == 255) { headers++; i += 3 }
		if (headers == 0) headers = 1
		print int((NR - headers * hlen) / 6)
	}'
}

addresses_getservers() {
	reply_bytes | awk '
		function hex(c) { return (c >= 48 && c <= 57) || (c >= 65 && c <= 70) || (c >= 97 && c <= 102) }
		function val(c) { return c <= 57 ? c - 48 : (c <= 70 ? c - 55 : c - 87) }
		{ b[NR] = $1 }
		END {
			for (i = 1; i <= NR; i++) {
				if (b[i] != 92) continue
				if (b[i + 1] == 69 && b[i + 2] == 79 && (b[i + 3] == 84 || b[i + 3] == 70)) { i += 3; continue }
				ishex = i + 12 <= NR && b[i + 7] != 92
				for (j = 1; ishex && j <= 12; j++) if (!hex(b[i + j])) ishex = 0
				if (ishex) {
					printf "%d.%d.%d.%d:%d\n", val(b[i+1]) * 16 + val(b[i+2]), val(b[i+3]) * 16 + val(b[i+4]), val(b[i+5]) * 16 + val(b[i+6]), val(b[i+7]) * 16 + val(b[i+8]), ((val(b[i+9]) * 16 + val(b[i+10])) * 256) + val(b[i+11]) * 16 + val(b[i+12])
					i += 12
				} else if (i + 6 <= NR) {
					printf "%d.%d.%d.%d:%d\n", b[i+1], b[i+2], b[i+3], b[i+4], b[i+5] * 256 + b[i+6]
					i += 6
				}
			}
		}'
}

addresses_packed() {
	reply_bytes | awk -v hlen="$1" -v le="${2:-}" '{ b[NR] = $1 } END {
		i = 1 + hlen
		while (i + 5 <= NR) {
			if (b[i] == 255 && b[i + 1] == 255 && b[i + 2] == 255 && b[i + 3] == 255) { i += hlen; continue }
			printf "%d.%d.%d.%d:%d\n", b[i], b[i+1], b[i+2], b[i+3], le ? b[i+5] * 256 + b[i+4] : b[i+4] * 256 + b[i+5]
			i += 6
		}
	}'
}

addresses_cube2() {
	awk '/^addserver/ { print $2 ":" $3 }' "${reply}"
}

addresses_jj2() {
	awk '/^[0-9.]+:[0-9]+ / { print $1 }' "${reply}"
}

info_jj2() {
	awk '/^[0-9.]+:[0-9]+ / {
		sub(/\r$/, "")
		max = ""
		name = ""
		if (match($0, /\[[0-9]+\/[0-9]+\] /)) {
			max = substr($0, RSTART + 1, RLENGTH - 3)
			sub(/^[0-9]+\//, "", max)
			name = substr($0, RSTART + RLENGTH)
		}
		print $1 "\t" name "\t" max "\t\t" $5
	}' "${reply}"
}

details_http() {
	local program
	program="$(cat "${here}/details.jq") (${details:-generic}) | row"
	if jq -e . "${reply}" >/dev/null 2>&1; then
		jq -r "${program}" "${reply}"
	elif [[ -n "${details}" ]]; then
		jq -Rrs "${program}" "${reply}"
	else
		{ grep -aoE '[0-9]{1,3}(\.[0-9]{1,3}){3}(:|[[:blank:]]+)[0-9]{1,5}' "${reply}" || true; } | sed -E 's/[[:blank:]]+/:/'
	fi
}

save_http() {
	[[ -n "${addrfile:-}" ]] || return 0
	{ details_http 2>/dev/null || true; } | awk -F '\t' '$1 ~ /^[a-z0-9.-]+:[0-9]+$/' | sort -t $'\t' -k1,1 -u >"${collected}"
	cut -f1 "${collected}" >"${addrfile}"
	awk -F '\t' '$2 != "" || $3 != "" || $4 != "" || $5 != ""' "${collected}" >"${addrfile%.txt}.info"
	[[ -s "${addrfile%.txt}.info" ]] || rm -f "${addrfile%.txt}.info"
}

clean_info() {
	jq -Rr 'split("\t") | select((.[0] // "") != "") | [.[0], ((.[1] // "") | gsub("[[:cntrl:]]"; " ") | gsub("^ +| +$"; "") | .[0:100]), ((.[2] // "") | if test("^[0-9]+$") then . else "" end), ((.[3] // "") | if test("^[0-9]+$") then . else "" end), ((.[4] // "") | gsub("[[:cntrl:]]"; "") | .[0:40])] | join("\t")' | sort -t $'\t' -k1,1 -u
}

save_info() {
	[[ -n "${addrfile:-}" ]] || return 0
	"$@" | clean_info >"${addrfile%.txt}.info" || true
}

tidy_info() {
	local info="${addrfile%.txt}.info"
	[[ -n "${addrfile:-}" && -s "${info}" ]] || return 0
	clean_info <"${info}" >"${info}.tmp" && mv "${info}.tmp" "${info}"
}

save_addresses() {
	[[ -n "${addrfile:-}" ]] || return 0
	"$@" | sort -u >"${addrfile}" || true
}

count_zandronum() {
	reply_bytes | awk '{ b[NR] = $1 } END {
		c = 0; i = 1
		while (i <= NR) {
			if (b[i] == 255 && b[i + 1] == 6 && b[i + 2] == 0 && b[i + 3] == 0 && b[i + 4] == 0 && b[i + 6] == 8) {
				i += 7
				while (i <= NR && b[i] != 0) { n = b[i]; c += n; i += 1 + 4 + n * 2 }
			}
			i++
		}
		print c
	}'
}

addresses_zandronum() {
	reply_bytes | awk '{ b[NR] = $1 } END {
		i = 1
		while (i <= NR) {
			if (b[i] == 255 && b[i + 1] == 6 && b[i + 2] == 0 && b[i + 3] == 0 && b[i + 4] == 0 && b[i + 6] == 8) {
				i += 7
				while (i <= NR && b[i] != 0) {
					n = b[i]
					for (k = 0; k < n && i + 6 + k * 2 <= NR; k++) printf "%d.%d.%d.%d:%d\n", b[i + 1], b[i + 2], b[i + 3], b[i + 4], b[i + 5 + k * 2] + b[i + 6 + k * 2] * 256
					i += 1 + 4 + n * 2
				}
			}
			i++
		}
	}'
}

addresses_odamex() {
	reply_bytes | awk '{ b[NR] = $1 } END {
		n = b[5] + b[6] * 256
		for (k = 0; k < n && 12 + k * 6 <= NR; k++) {
			p = 7 + k * 6
			printf "%d.%d.%d.%d:%d\n", b[p], b[p + 1], b[p + 2], b[p + 3], b[p + 4] + b[p + 5] * 256
		}
	}'
}

addresses_chocolatedoom() {
	tail -c +3 "${reply}" | tr '\0' '\n' | grep -aE '^[0-9]{1,3}(\.[0-9]{1,3}){3}:[0-9]{1,5}$' || true
}

count_odamex() {
	reply_bytes | awk 'NR == 5 { lo = $1 } NR == 6 { hi = $1 } END { print lo + hi * 256 }'
}

count_chocolatedoom() {
	reply_bytes | awk 'NR > 2 && $1 == 0 { c++ } END { print c + 0 }'
}

addresses_mta() {
	reply_bytes | awk '{ b[NR] = $1 } END {
		p = 17
		while (p + 7 <= NR) {
			len = b[p] * 256 + b[p + 1]
			if (len < 8 || p + len - 1 > NR) exit
			printf "%d.%d.%d.%d:%d\n", b[p + 5], b[p + 4], b[p + 3], b[p + 2], b[p + 6] * 256 + b[p + 7]
			p += len
		}
	}'
}

info_mta() {
	reply_bytes | LC_ALL=C awk '
		function text(o, end, s, j) {
			s = ""
			for (j = 1; j <= b[o] && o + j < end; j++) s = s sprintf("%c", b[o + j])
			return s
		}
		{ b[NR] = $1 }
		END {
			flags = b[5] * 16777216 + b[6] * 65536 + b[7] * 256 + b[8]
			p = 17
			while (p + 7 <= NR) {
				len = b[p] * 256 + b[p + 1]
				if (len < 8 || p + len - 1 > NR) exit
				end = p + len
				o = p + 8
				max = name = version = ""
				if (int(flags / 4) % 2) o += 2
				if (int(flags / 8) % 2) { max = b[o] * 256 + b[o + 1]; o += 2 }
				if (int(flags / 16) % 2) o += 1 + b[o]
				if (int(flags / 32) % 2) { name = text(o, end); o += 1 + b[o] }
				if (int(flags / 64) % 2) o += 1 + b[o]
				if (int(flags / 128) % 2) o += 1 + b[o]
				if (int(flags / 256) % 2 && o < end) version = text(o, end)
				printf "%d.%d.%d.%d:%d\t%s\t%s\t\t%s\n", b[p + 5], b[p + 4], b[p + 3], b[p + 2], b[p + 6] * 256 + b[p + 7], name, max, version
				p += len
			}
		}'
}

addresses_tribes1() {
	reply_bytes | awk '{ b[NR] = $1 } END {
		for (i = 1; i + 7 <= NR; i++) {
			if (b[i] == 16 && b[i + 1] == 6 && b[i + 4] == 1 && b[i + 5] == 2 && b[i + 6] == 0 && b[i + 7] == 102) starts[++n] = i
		}
		for (k = 1; k <= n; k++) {
			end = (k < n ? starts[k + 1] : NR + 1)
			num = b[starts[k] + 2]
			part[num] = ""
			for (j = starts[k] + 8; j < end; j++) part[num] = part[num] " " b[j]
			if (num > total) total = num
		}
		data = ""
		for (k = 1; k <= total; k++) data = data part[k]
		m = split(data, d, " ")
		p = 1
		p += 1 + d[p]
		p += 1 + d[p]
		while (p <= m) {
			p++
			count = d[p++]
			for (c = 0; c < count && p + 6 <= m; c++) {
				if (d[p] != 6) exit
				printf "%d.%d.%d.%d:%d\n", d[p + 1], d[p + 2], d[p + 3], d[p + 4], d[p + 5] + d[p + 6] * 256
				p += 7
			}
		}
	}'
}

fetch_pages() {
	local template="$1" next="$2" number try body more
	body="$(mktemp)"
	for ((number = 1; number <= 500; number++)); do
		for try in 1 2 3 4; do
			if curl -fsSL --compressed --max-time 25 -A "${user_agent}" -o "${body}" "${template//\{page\}/${number}}" 2>/dev/null; then break; fi
			if ((try == 4)); then
				rm -f "${body}"
				return 1
			fi
			sleep "${page_retry}"
		done
		cat "${body}" >>"${reply}"
		more="$(jq -r "${next}" "${body}" 2>/dev/null)" || more=""
		if [[ "${more}" != true ]]; then
			rm -f "${body}"
			[[ "${more}" == false ]]
			return
		fi
		sleep "${page_gap}"
	done
	rm -f "${body}"
	return 1
}

probe_once() {
	local host="$1" type="$2" port="$3" game="$4" protocol="$5" gamename="$6" key="$7" url="$8" jqexpr="$9" pattern="${10}" count rc format="${11:-text}" push="${12:-false}" appid="${13:-}" token_url="${14:-}" relay="${15:-false}" blocked="${16:-}" post="${17:-}" details="${18:-}" next="${19:-}" accept="${20:-}" split="${21:-}" token replied version try saved
	local -a versions unanswered
	if [[ "${relay}" == true ]]; then
		if ! curl -fsS --max-time 25 -A "${user_agent}" -o "${reply}" "${relay_url}/api/master-query/${host}/${port}/${type}" 2>/dev/null ||
			! jq -e '(.status | IN("online", "no-response")) and (.servers | type == "array")' "${reply}" >/dev/null 2>&1; then
			echo "skip||relay-unavailable"
		elif [[ "$(jq -r '.status' "${reply}")" == online ]]; then
			save_addresses jq -r '.servers[]' "${reply}"
			echo "online|$(jq '.servers | length' "${reply}")"
		else
			echo "no-response||no-reply"
		fi
		return 0
	fi
	case "${type}" in
	tcp)
		# shellcheck disable=SC2016 # Positional arguments expand in the child shell.
		if timeout 5 bash -c 'exec 3<>"/dev/tcp/$1/$2"' _ "${host}" "${port}" 2>/dev/null; then
			echo "online|"
		else
			echo "no-response||connection-failed"
		fi
		;;
	jj2)
		# shellcheck disable=SC2016 # Positional arguments expand in the child shell.
		timeout 8 bash -c 'exec 3<>"/dev/tcp/$1/$2" && cat <&3' _ "${host}" "${port}" >"${reply}" 2>/dev/null || true
		if [[ -s "${reply}" ]]; then
			save_addresses addresses_jj2
			save_info info_jj2
			echo "online|$(grep -cE '^[0-9.]+:[0-9]+ ' "${reply}" || true)"
		fi
		;;
	cube2)
		{
			printf 'list\n'
			sleep 3
		} | timeout 8 nc "${host}" "${port}" >"${reply}" 2>/dev/null || true
		if [[ -s "${reply}" ]]; then
			save_addresses addresses_cube2
			echo "online|$(grep -c '^addserver' "${reply}" || true)"
		fi
		;;
	http)
		if [[ -n "${token_url}" ]]; then
			if ! token="$(curl -fsSL --max-time 25 -A "${user_agent}" "${token_url}" 2>/dev/null | jq -r '.token // empty | @uri' 2>/dev/null)" || [[ -z "${token}" ]]; then
				echo "no-response||token-failed"
				return 0
			fi
			url="${url//\{token\}/${token}}"
		fi
		read -ra pages <<<"${url}"
		method=()
		[[ "${post}" == true ]] && method=(--data "")
		[[ -n "${accept}" ]] && method+=(-H "Accept: ${accept}")
		fetched=true
		: >"${reply}"
		for page in "${pages[@]}"; do
			if [[ "${page}" == *"{page}"* ]]; then
				fetch_pages "${page}" "${next}" && continue
				fetched=false
				break
			fi
			saved="${work}/$(printf '%s' "${post}|${accept}|${page}" | sha1sum | cut -c1-16).body"
			if [[ ! -e "${saved}" ]]; then
				if ! curl -fsSL --compressed --max-time 25 -A "${user_agent}" "${method[@]}" "${page}" >"${saved}.part" 2>/dev/null; then
					rm -f "${saved}.part"
					fetched=false
					break
				fi
				mv "${saved}.part" "${saved}"
			fi
			cat "${saved}" >>"${reply}"
		done
		if [[ "${fetched}" == true ]]; then
			if [[ -n "${blocked}" ]] && grep -aqE "${blocked}" "${reply}"; then
				echo "skip||blocked"
				return 0
			fi
			count=""
			if [[ -n "${jqexpr}" ]]; then
				count="$(jq -r "${jqexpr}" "${reply}" 2>/dev/null)" || count=""
			elif [[ -n "${pattern}" ]]; then
				count="$({ grep -aoE "${pattern}" "${reply}" || true; } | wc -l)"
			fi
			[[ "${count}" =~ ^[0-9]+$ ]] || count=""
			save_http
			echo "online|${count}"
		fi
		;;
	fivem)
		if curl -fsSL --max-time 120 -A "${user_agent}" "${url}" -o "${reply}" 2>/dev/null &&
			count="$("${here}/frame-count" "${addrfile:-}" "${addrfile:+${collected}}" <"${reply}")"; then
			if [[ -n "${addrfile:-}" ]]; then
				sort -u -o "${addrfile}" "${addrfile}"
				sort -t $'\t' -k1,1 -u "${collected}" >"${addrfile%.txt}.info"
			fi
			echo "online|${count}"
		fi
		;;
	mta)
		if curl -fsSL --max-time 25 -A "${user_agent}" "${url}" -o "${reply}" 2>/dev/null &&
			[[ "$(od -An -N4 -tu1 "${reply}" | tr -s ' ')" == " 0 0 0 2" ]]; then
			save_addresses addresses_mta
			save_info info_mta
			echo "online|$(addresses_mta | wc -l)"
		fi
		;;
	gamespy)
		if count="$(timeout 20 "${here}/gamespy-list.sh" "${host}" "${port}" "${gamename}" "${key}" "${addrfile:-}" "${format}" "${push}")"; then
			echo "online|${count}"
		else
			rc=$?
			case "${rc}" in
			2) echo "no-response||connection-failed" ;;
			3) echo "no-response||challenge-incomplete" ;;
			4) echo "no-response||validation-rejected" ;;
			5) echo "no-response||incomplete-response" ;;
			124) echo "no-response||timeout" ;;
			*) echo "no-response||query-failed" ;;
			esac
		fi
		;;
	enctypex)
		if count="$(timeout 30 "${ENCTYPEX:-${here}/enctypex}" "${host}" "${port}" "${gamename}" "${key}" "${addrfile:-}" "${addrfile:+${addrfile%.txt}.info}" 2>/dev/null)"; then
			tidy_info
			echo "online|${count}"
		else
			rc=$?
			if [[ "${rc}" == 124 ]]; then echo "no-response||timeout"; else echo "no-response||query-failed"; fi
		fi
		;;
	getservers)
		replied=false
		: >"${collected}"
		read -ra versions <<<"${protocol}"
		for try in 1 2 3; do
			unanswered=()
			for version in "${versions[@]}"; do
				if udp_query "${host}" "${port}" "\xff\xff\xff\xffgetservers ${game:+${game} }${version} full empty"; then
					replied=true
					addresses_getservers >>"${collected}"
				else
					unanswered+=("${version}")
				fi
			done
			versions=("${unanswered[@]}")
			if [[ "${replied}" == false ]] || ((${#versions[@]} == 0 || try == 3)); then break; fi
			sleep "${min_interval}"
		done
		if [[ "${replied}" == true ]]; then
			save_addresses cat "${collected}"
			echo "online|$(sort -u "${collected}" | grep -c . || true)$( ((${#versions[@]})) && echo "|partial-count")"
		fi
		;;
	q2query)
		udp_query "${host}" "${port}" "query" && save_addresses addresses_packed 12 && echo "online|$(count_packed 12)"
		;;
	qwquery)
		udp_query "${host}" "${port}" "c\n" && save_addresses addresses_packed 6 && echo "online|$(count_packed 6)"
		;;
	idtech4)
		udp_query "${host}" "${port}" "\xff\xffgetServers\x00$(int32le "${protocol}")\x00\x00\x00\x00" && save_addresses addresses_packed 10 le && echo "online|$(count_packed 10)"
		;;
	zandronum)
		udp_query "${host}" "${port}" "\xff\x7c\x5d\x56\x00\x02\x00" && save_addresses addresses_zandronum && echo "online|$(count_zandronum)"
		;;
	odamex)
		udp_query "${host}" "${port}" "\xa3\xdb\x0b\x00" && save_addresses addresses_odamex && echo "online|$(count_odamex)"
		;;
	chocolatedoom)
		udp_query "${host}" "${port}" "\x00\x02" && save_addresses addresses_chocolatedoom && echo "online|$(count_chocolatedoom)"
		;;
	tribes1)
		udp_query "${host}" "${port}" "\x10\x03\xff\x00\x01\x02" && save_addresses addresses_tribes1 && echo "online|$(addresses_tribes1 | sort -u | wc -l)"
		;;
	ut2004)
		: >"${collected}"
		rc=0
		timeout 60 "${UT2004_LIST:-${here}/ut2004-list}" "${host}" "${port}" "${collected}" "${addrfile:+${addrfile%.txt}.info}" >/dev/null || rc=$?
		case "${rc}" in
		0)
			save_addresses cat "${collected}"
			tidy_info
			echo "online|$(sort -u "${collected}" | grep -c . || true)"
			;;
		2) echo "no-response||connection-failed" ;;
		4) echo "no-response||validation-rejected" ;;
		124) echo "no-response||timeout" ;;
		*) echo "no-response||query-failed" ;;
		esac
		;;
	steam)
		if [[ -z "${STEAM_API_KEY:-}" ]]; then
			echo "skip||no-api-key"
		else
			rc=0
			count="$(STEAM_SPLIT_MODE="${split}" timeout 600 "${here}/steam-list.sh" "${appid}" "${addrfile:-}" "${addrfile:+${addrfile%.txt}.info}")" || rc=$?
			case "${rc}" in
			0) echo "online|${count}" ;;
			3) echo "online|${count}|partial-count" ;;
			*) echo "no-response||query-failed" ;;
			esac
		fi
		;;
	esac
	return 0
}

probe() {
	local result
	if ! resolves "$1"; then
		echo "no-dns||dns-resolution-failed"
		return
	fi
	if [[ "$2" == "dns" ]]; then
		echo "dns-only|"
		return
	fi
	result="$(probe_once "$@")"
	echo "${result:-no-response||no-reply}"
}

check_group() {
	local queue_file="$1" result_file="$2" gap="$3" budget="$4" attempt entry host endpoint cached cached_error streak due addrfile status servers error pause earliest
	local -a pending queue waiting fields unprobed retried
	local -A retry_after=() transport_down=() address_indexed=() probed=() answered=() silent_streak=()
	local next_query=0
	reply="$(mktemp)"
	collected="$(mktemp)"
	mapfile -t pending <"${queue_file}"
	for attempt in 1 2 3; do
		# Failures are retried only after the rest of the pass has been checked.
		queue=("${pending[@]}")
		pending=()
		transport_down=()
		silent_streak=()
		while ((${#queue[@]})); do
			waiting=()
			earliest=0
			for entry in "${queue[@]}"; do
				mapfile -t fields < <(jq -r '.[0], (.[1] | .type, .port, .game, (.protocol | if type == "array" then map(tostring) | join(" ") else . end), .gamename, .key, (.url | if type == "array" then join(" ") else . end), .jq, .pattern, .format, .push, .appid, .token_url, .relay, .blocked, .post, .details, .next, .accept, .split) | . // "" | tostring' <<<"${entry}")
				host="${fields[0]}"
				endpoint="${host}:${fields[2]}"
				cached=false
				cached_error="${transport_down[${endpoint}]:-}"
				if [[ "${fields[1]}" =~ ^(gamespy|enctypex|tcp)$ && -n "${cached_error}" ]]; then
					# A refused or silent connection is shared by every game on this endpoint.
					status=no-response servers="" error="${cached_error}" cached=true
				elif [[ "${budget}" == 0 ]]; then
					status=skip servers="" error=budget-spent
				else
					due="${retry_after[${entry}]:-0}"
					((next_query > due)) && due="${next_query}"
					if ((SECONDS < due)); then
						waiting+=("${entry}")
						if ((earliest == 0 || due < earliest)); then earliest="${due}"; fi
						continue
					fi
					addrfile=""
					if [[ -n "${ADDRESS_DIR:-}" ]] && [[ "$(jq -r '.[1].addresses' <<<"${entry}")" != false ]]; then
						addrfile="${ADDRESS_DIR}/$(printf '%s' "${entry}" | sha1sum | cut -c1-16).txt"
						rm -f "${addrfile}" "${addrfile%.txt}.info"
						if [[ -z "${address_indexed[${entry}]:-}" ]]; then
							printf '%s\t%s\n' "${entry}" "${addrfile}" >>"${ADDRESS_DIR}/index.tsv"
							address_indexed["${entry}"]=1
						fi
					fi
					IFS='|' read -r status servers error < <(probe "${fields[@]}")
					[[ "${status}" == skip ]] || next_query=$((SECONDS + gap))
					if [[ -n "${budget}" && "${status}" != skip ]]; then budget=$((budget - 1)); fi
					probed["${entry}"]=1
					if [[ "${error}" == connection-failed ]]; then
						transport_down["${endpoint}"]=connection-failed
					elif [[ "${error}" == timeout || "${error}" == challenge-incomplete ]]; then
						streak=$((${silent_streak[${endpoint}]:-0} + 1))
						silent_streak["${endpoint}"]="${streak}"
						if [[ -z "${answered[${endpoint}]:-}" ]] && ((streak >= silent_limit)); then
							transport_down["${endpoint}"]="${error}"
						fi
					else
						silent_streak["${endpoint}"]=0
						if [[ "${status}" == online ]]; then answered["${endpoint}"]=1; fi
					fi
				fi
				printf '%-12s %6s  %s %s %s attempt=%s/3%s%s\n' "${status}" "${servers}" "${host}" "${fields[1]}" "${fields[5]}" "${attempt}" "${error:+ reason=${error}}" "$(if [[ "${cached}" == true ]]; then printf ' cached-endpoint-failure'; fi)" >&2
				[[ "${error}" == budget-spent && -n "${probed[${entry}]:-}" ]] || jq -nc --arg k "${entry}" --arg s "${status}" --arg n "${servers}" --arg e "${error}" '{($k): {status: $s, servers: (if $n == "" then null else ($n | tonumber) end), error: $e}}' >>"${result_file}"
				if [[ "${status}" == no-response || "${status}" == no-dns ]] && ((attempt < 3)); then
					pending+=("${entry}")
					retry_after["${entry}"]=$((SECONDS + attempt * retry_delay))
				fi
			done
			queue=("${waiting[@]}")
			if ((${#queue[@]})); then
				pause=$((earliest - SECONDS))
				((pause > 0)) || pause=1
				sleep "${pause}"
			fi
		done
		((${#pending[@]})) || break
		unprobed=()
		retried=()
		for entry in "${pending[@]}"; do
			if [[ -n "${probed[${entry}]:-}" ]]; then retried+=("${entry}"); else unprobed+=("${entry}"); fi
		done
		pending=("${unprobed[@]}" "${retried[@]}")
	done
	rm -f "${reply}" "${collected}"
	: >"${queue_file%.queue}.done"
}

if [[ -n "${ADDRESS_DIR:-}" ]]; then
	mkdir -p "${ADDRESS_DIR}"
	[[ -n "${recheck}" ]] || : >"${ADDRESS_DIR}/index.tsv"
fi
declare -A rate_keys=() host_gaps=() queue_gaps=() host_budgets=() queue_budgets=()
jq -r '[.games[].masters[] | select(.interval) | [.host, .interval]] | group_by(.[0])[] | [.[0][0], (map(.[1]) | max)] | @tsv' "${file}" >"${work}/gaps"
while IFS=$'\t' read -r host gap; do
	host_gaps["${host}"]="${gap}"
done <"${work}/gaps"
jq -r '[.games[].masters[] | select(.per_run) | [.host, .per_run]] | group_by(.[0])[] | [.[0][0], (map(.[1]) | min)] | @tsv' "${file}" >"${work}/budgets"
while IFS=$'\t' read -r host budget; do
	host_budgets["${host}"]="${budget}"
done <"${work}/budgets"
jq -c --arg recheck "${recheck}" --arg today "${today}" '[.games[].masters[] | select($recheck == "" or ((.status == "no-response" or .status == "no-dns") and .last_checked == $today)) | {k: [.host, .probe], c: (.last_checked // "")}] | group_by(.k) | map({k: .[0].k, c: (map(.c) | min)}) | sort_by(.c)[] | .k' "${file}" >"${work}/entries"
while IFS= read -r entry; do
	host="$(jq -r '.[0]' <<<"${entry}")"
	if [[ -z "${rate_keys[${host}]:-}" ]]; then
		ip="$(getent ahostsv4 "${host}" | awk 'NR==1 {print $1}')" || true
		rate_keys["${host}"]="${ip:-${host}}"
	fi
	queue_file="${work}/$(printf '%s' "${rate_keys[${host}]}" | sha1sum | cut -c1-16).queue"
	gap="${host_gaps[${host}]:-${min_interval}}"
	((gap > ${queue_gaps[${queue_file}]:-${min_interval}})) || gap="${queue_gaps[${queue_file}]:-${min_interval}}"
	queue_gaps["${queue_file}"]="${gap}"
	budget="${host_budgets[${host}]:-}"
	if [[ -n "${budget}" ]]; then
		if [[ -z "${queue_budgets[${queue_file}]:-}" ]] || ((budget < queue_budgets[${queue_file}])); then queue_budgets["${queue_file}"]="${budget}"; fi
	fi
	printf '%s\n' "${entry}" >>"${queue_file}"
done <"${work}/entries"
for queue_file in "${!queue_gaps[@]}"; do
	printf '%s\t%s\n' "$(($(wc -l <"${queue_file}") * (queue_gaps[${queue_file}] + 1)))" "${queue_file}"
done | sort -rn | cut -f2 >"${work}/order"
running=0
while IFS= read -r queue_file; do
	if ((running >= workers)); then
		wait -n || true
		running=$((running - 1))
	fi
	check_group "${queue_file}" "${queue_file%.queue}.result" "${queue_gaps[${queue_file}]}" "${queue_budgets[${queue_file}]:-}" &
	running=$((running + 1))
done <"${work}/order"
wait
while IFS= read -r queue_file; do
	[[ -e "${queue_file%.queue}.done" ]] || echo "Checks for $(jq -r '.[0]' "${queue_file}" | sort -u | paste -sd, -) did not finish; they keep their previous status" >&2
done <"${work}/order"
find "${work}" -name '*.result' -exec cat {} + | jq -s 'add // {}' >"${work}/results.json"

jq --slurpfile results "${work}/results.json" --arg today "${today}" --arg full_since "$(date -u -d "${today} -14 days" +%F)" '
	.checked = $today
	| .games[].masters[] |= (
		$results[0][[.host, .probe] | tojson] as $r
		| if $r == null or $r.status == "skip" then . else
		(.last_checked == $today) as $again
		| (.status == "no-response" or .status == "no-dns") as $was_down
		| .status = $r.status
		| ($r.error == "partial-count" and .last_full_count != null and .last_full_count > $full_since and (.servers // 0) > ($r.servers // 0)) as $keep_count
		| .servers = (if .probe.count == false then null elif $keep_count then .servers else $r.servers end)
		| if $r.status == "online" and $r.error == "" and .probe.count != false and ((.probe.protocol | type) == "array" or .probe.type == "steam") then .last_full_count = $today else . end
		| if $r.error != "" then .check_error = $r.error else del(.check_error) end
		| if .status == "no-response" or .status == "no-dns" then
			.failed_checks = ([(if $again then (.failed_checks // 1) else (.failed_checks // (if $was_down then 1 else 0 end)) + 1 end), 3] | min)
		else del(.failed_checks) end
		| .last_seen = (if .status == "online" then $today else (.last_seen // null) end)
		| .last_checked = $today
		end
	)' "${file}" >"${file}.tmp"
mv "${file}.tmp" "${file}"

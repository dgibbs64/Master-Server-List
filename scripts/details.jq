def pick($keys): . as $o | (reduce keys_unsorted[] as $k ({}; .[$k | ascii_downcase] //= $k)) as $m | [$keys[] | $m[.] // empty | $o[.] | select(. != null and . != "")] | first;
def clean: if type == "string" then gsub("[[:cntrl:]]"; " ") | gsub("^ +| +$"; "") | .[0:100] elif type == "number" then tostring else "" end;
def num: if type == "number" then floor | tostring elif type == "string" and test("^[0-9]+$") then . else "" end;
def row: [(.[0] | ascii_downcase), (.[1] | clean), (.[2] | num), (.[3] | num), (.[4] | clean | .[0:40])] | @tsv;
def generic:
	["ip", "address", "addresses", "serverip", "serveraddress", "host"] as $addr
	| ..
	| objects
	| select(any(keys_unsorted[]; ascii_downcase | IN($addr[])))
	| pick(["port", "serverport"]) as $port
	| pick(["hostname_plain", "name", "hostname", "servername", "server_name", "sname", "hn", "title", "sv_hostname"]) as $name
	| pick(["maxplayers", "max_players", "maxclients", "max_clients", "max-clients", "clients_max", "players_max", "player_max", "max_player_count", "maxconnections", "playerlimit", "maxplayer", "maxslots", "max_slots", "slots", "playersmax", "sv_maxclients", "pm", "max"]) as $max
	| . as $o
	| keys_unsorted[]
	| select(ascii_downcase | IN($addr[]))
	| $o[.]
	| if type == "array" then .[] else . end
	| strings
	| capture("(?<h>[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)+)(:(?<p>[0-9]{1,5}))?/?$")
	| select(.p != null or $port != null)
	| ["\(.h):\(.p // ($port | tostring))", $name, $max];
def hex: ascii_downcase | explode | map(if . >= 97 then . - 87 else . - 48 end) | .[0] * 16 + .[1];
def urld: gsub("%(?<h>[0-7][0-9A-Fa-f])"; [.h | hex] | implode);
def html: gsub("<[^>]*>"; "") | gsub("&amp;"; "&") | gsub("&lt;"; "<") | gsub("&gt;"; ">") | gsub("&quot;"; "\"") | gsub("&#0?39;|&#x27;"; "'");
def attr($k): (capture("\\b\($k)=\"(?<v>[^\"]*)\"") | .v | html) // null;
def lines: split("\n")[] | sub("\r$"; "");

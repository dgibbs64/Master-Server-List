#!/usr/bin/env python3
import asyncio
import ipaddress
import json
import os
import re
import sys
import time

QUERIES = {
    "gamespy": b"\\info\\",
    "quake3": b"\xff\xff\xff\xffgetinfo x\n",
    "quake2": b"\xff\xff\xff\xffstatus\n",
    "quakeworld": b"\xff\xff\xff\xffstatus\n",
    "doom3": b"\xff\xffgetInfo\x00\x00\x00\x00\x00",
    "goldsrc": b"\xff\xff\xff\xffdetails\x00",
}
PROBE_PROTOCOLS = {
    "gamespy": "gamespy",
    "getservers": "quake3",
    "q2query": "quake2",
    "qwquery": "quakeworld",
    "idtech4": "doom3",
}
GAME_PROTOCOLS = {"Half-Life (WON)": "goldsrc"}
NAME_KEYS = ("hostname", "sv_hostname", "si_name", "name")
MAX_KEYS = ("maxplayers", "sv_maxclients", "maxclients", "si_maxplayers")
VERSION_KEYS = ("gamever", "version", "shortversion", "si_version")
COLOUR = re.compile(r"\^(c[0-9a-fA-F]{6}|a[0-9a-fA-F]{2}|x[0-9a-fA-F]{3}|.)")
BLOCKED = [ipaddress.ip_network(n) for n in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3")]


def public(address):
    host, _, port = address.rpartition(":")
    try:
        ip = ipaddress.IPv4Address(host)
        port = int(port)
    except ValueError:
        return False
    return 0 < port < 65536 and not any(ip in net for net in BLOCKED)


def decode(raw, protocol):
    if protocol == "quakeworld":
        chars = []
        for b in raw:
            b &= 0x7F
            if 0x12 <= b <= 0x1B:
                chars.append(chr(b - 0x12 + 48))
            else:
                chars.append(chr(b) if b >= 32 else " ")
        return "".join(chars)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def clean(text):
    text = COLOUR.sub("", text)
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:100]


def number(value):
    value = (value or "").strip()
    return value if value.isdigit() and int(value) < 100000 else ""


def keyvalues(text):
    start = text.find("\\")
    if start < 0:
        return {}
    body = text[start + 1 :]
    if "\n" in body:
        body = body.split("\n", 1)[0]
    parts = body.split("\\")
    return {parts[i].lower(): parts[i + 1] for i in range(0, len(parts) - 1, 2)}


def parse_a2s(data):
    body = data[4:]
    if not body:
        return {}
    kind, rest = body[:1], body[1:]
    fields = {}
    if kind == b"I":
        strings = rest[1:].split(b"\x00", 4)
        if len(strings) == 5 and len(strings[4]) >= 4:
            fields = {"hostname": strings[0], "maxplayers": str(strings[4][3])}
    elif kind == b"m":
        strings = rest.split(b"\x00", 5)
        if len(strings) == 6 and len(strings[5]) >= 2:
            fields = {"hostname": strings[1], "maxplayers": str(strings[5][1])}
    if "hostname" in fields:
        fields["hostname"] = decode(fields["hostname"], "goldsrc")
    return fields


def parse_doom3(data, protocol):
    tokens = data.split(b"\x00")
    fields = {}
    for i, token in enumerate(tokens[:-1]):
        for key in ("si_name", "si_maxPlayers", "si_version"):
            if token.endswith(key.encode()) and key.lower() not in fields:
                fields[key.lower()] = decode(tokens[i + 1], protocol)
    return fields


def parse(data, protocol):
    if protocol == "goldsrc":
        fields = parse_a2s(data)
    elif protocol == "doom3":
        fields = parse_doom3(data, protocol)
    else:
        fields = keyvalues(decode(data, protocol))
    name = next((clean(fields[k]) for k in NAME_KEYS if fields.get(k)), "")
    maximum = next((number(fields[k]) for k in MAX_KEYS if number(fields.get(k))), "")
    version = next((clean(fields[k])[:40] for k in VERSION_KEYS if fields.get(k)), "")
    gameport = number(fields.get("hostport")) if protocol == "gamespy" else ""
    if not name and not maximum:
        return None
    return name, maximum, gameport, version


class Collector(asyncio.DatagramProtocol):
    def __init__(self):
        self.replies = {}

    def datagram_received(self, data, addr):
        self.replies.setdefault(f"{addr[0]}:{addr[1]}", []).append(data)

    def error_received(self, exc):
        pass


async def scan(protocol, addresses, rate, wait, deadline):
    loop = asyncio.get_running_loop()
    transport, collector = await loop.create_datagram_endpoint(Collector, local_addr=("0.0.0.0", 0))
    query = QUERIES[protocol]
    results = {}
    sent = 0
    try:
        for attempt in range(2):
            pending = [a for a in addresses if a not in results]
            if not pending:
                break
            for i, address in enumerate(pending):
                if time.monotonic() > deadline:
                    break
                host, _, port = address.rpartition(":")
                try:
                    transport.sendto(query, (host, int(port)))
                    sent += 1
                except OSError:
                    pass
                if i % rate == rate - 1:
                    await asyncio.sleep(1)
            await asyncio.sleep(wait)
            for address in pending:
                packets = collector.replies.pop(address, None)
                if packets:
                    parsed = parse(b"".join(packets), protocol)
                    if parsed:
                        results[address] = parsed
            if time.monotonic() > deadline:
                break
    finally:
        transport.close()
    return results, sent


def load_games(servers):
    games = {}
    try:
        with open(servers, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return games
    for game in data.get("games", []):
        for master in game.get("masters", []):
            key = json.dumps([master.get("host"), master.get("probe")], separators=(",", ":"), ensure_ascii=False)
            games.setdefault(key, game.get("name"))
    return games


def main():
    if os.environ.get("SERVER_SCAN", "on") == "off":
        return 0
    address_dir = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("ADDRESS_DIR", "")
    servers = sys.argv[2] if len(sys.argv) > 2 else "servers.json"
    budget = int(os.environ.get("SCAN_BUDGET", "600"))
    rate = max(1, int(os.environ.get("SCAN_RATE", "500")))
    wait = float(os.environ.get("SCAN_WAIT", "2"))
    index = os.path.join(address_dir, "index.tsv")
    if not address_dir or not os.path.exists(index):
        print("No address index", file=sys.stderr)
        return 0
    games = load_games(servers)
    files = {}
    with open(index, encoding="utf-8") as f:
        for line in f:
            entry, _, path = line.rstrip("\n").partition("\t")
            try:
                host, probe = json.loads(entry)
            except (ValueError, TypeError):
                continue
            protocol = GAME_PROTOCOLS.get(games.get(entry)) or PROBE_PROTOCOLS.get((probe or {}).get("type"))
            if not protocol or not os.path.exists(path) or os.path.exists(path[:-4] + ".info"):
                continue
            with open(path, encoding="utf-8", errors="replace") as a:
                addresses = {x.strip() for x in a if public(x.strip())}
            if addresses:
                files[path] = (protocol, addresses)
    wanted = {}
    for protocol, addresses in files.values():
        wanted.setdefault(protocol, set()).update(addresses)
    started = time.monotonic()
    deadline = started + budget
    results = {}
    for protocol in sorted(wanted, key=lambda p: len(wanted[p])):
        found, sent = asyncio.run(scan(protocol, sorted(wanted[protocol]), rate, wait, deadline))
        named = sum(1 for r in found.values() if r[0])
        print(f"{protocol}: {len(wanted[protocol])} servers, {sent} queries, {len(found)} answered, {named} named", file=sys.stderr)
        results[protocol] = found
    for path, (protocol, addresses) in files.items():
        rows = []
        for address in sorted(addresses):
            hit = results.get(protocol, {}).get(address)
            if hit:
                rows.append("\t".join((address,) + hit))
        if rows:
            with open(path[:-4] + ".info", "w", encoding="utf-8") as out:
                out.write("\n".join(rows) + "\n")
    print(f"Scan took {time.monotonic() - started:.0f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"Server scan failed: {exc}", file=sys.stderr)
        sys.exit(0)

#!/usr/bin/env python3
import asyncio
import base64
import html
import ipaddress
import json
import os
import re
import struct
import sys
import time

QUERIES = {
    "gamespy": b"\\info\\",
    "quake3": b"\xff\xff\xff\xffgetinfo x\n",
    "quake2": b"\xff\xff\xff\xffstatus\n",
    "quakeworld": b"\xff\xff\xff\xffstatus\n",
    "doom3": b"\xff\xffgetInfo\x00\x00\x00\x00\x00",
    "goldsrc": b"\xff\xff\xff\xffdetails\x00",
    "source": b"\xff\xff\xff\xffTSource Engine Query\x00",
    "thefront": b"\xff\xff\xff\xffV",
    "gamespy2": b"\xfe\xfd\x00scan\xff\x00\x00",
    "gamespy3": b"\xfe\xfd\x00scan\xff\xff\xff\x01",
    "flashpoint": b"\\info\\",
    "hexenworld": b"\xff\xff\xff\xff\xffstatus\n",
    "sauerbraten": b"\x01",
    "assaultcube": b"\x01",
    "tesseract": b"\xff\xff\x01",
    "tribes": b"b++",
    "tribes2": b"\x0e\x02scan",
    "chocolatedoom": b"\x00\x0d",
    "odamex": struct.pack("<4I", 0xAD011002, 12 * 256 + 40, 7, 1),
    "zandronum": b"\xff" + struct.pack("<4I", 199, 0x21, 1, 0),
    "vcmp": lambda host, port: b"VCMP" + ipaddress.IPv4Address(host).packed + struct.pack("<H", port) + b"i",
}
QUERY_OFFSETS = {"flashpoint": 1, "sauerbraten": 1, "assaultcube": 1}
CHALLENGES = {"source": b"", "thefront": b"\xff\xff\xff\xff"}
WEB_PROTOCOLS = ("warband", "eldewrito")
PROBE_PROTOCOLS = {
    "gamespy": "gamespy",
    "getservers": "quake3",
    "q2query": "quake2",
    "qwquery": "quakeworld",
    "idtech4": "doom3",
}
GAME_PROTOCOLS = {
    "AssaultCube": "assaultcube",
    "Battlefield 2": "gamespy3",
    "Chocolate Doom": "chocolatedoom",
    "Contract J.A.C.K.": "gamespy",
    "Daikatana": "gamespy",
    "Half-Life (WON)": "goldsrc",
    "Halo Online (ElDewrito)": "eldewrito",
    "Halo: Combat Evolved": "gamespy2",
    "Halo: Custom Edition": "gamespy2",
    "HeXenWorld": "hexenworld",
    "Mount & Blade: Warband": "warband",
    "Odamex": "odamex",
    "Operation Flashpoint / Arma: Cold War Assault": "flashpoint",
    "Quake 2": "quake2",
    "QuakeWorld": "quakeworld",
    "Red Eclipse": "sauerbraten",
    "Sauerbraten": "sauerbraten",
    "Serious Sam 2": "gamespy2",
    "SiN": "gamespy",
    "Starsiege: Tribes": "tribes",
    "Tesseract": "tesseract",
    "The Front": "thefront",
    "Tribes 2": "tribes2",
    "Vice City Multiplayer (VC:MP)": "vcmp",
    "Xash3D FWGS (Half-Life)": "source",
    "Zandronum": "zandronum",
}
NAME_KEYS = ("hostname", "sv_hostname", "si_name", "name")
MAX_KEYS = ("maxplayers", "sv_maxclients", "maxclients", "si_maxplayers")
VERSION_KEYS = ("gamever", "version", "shortversion", "si_version")
COLOUR = re.compile(r"\^(c[0-9a-fA-F]{6}|f[0-9]|a[0-9a-fA-F]{2}|x[0-9a-fA-F]{3}|.)")
CUBE_CHARS = (
    "\0ÀÁÂÃÄÅÆÇ\t\n\v\f\rÈÉÊËÌÍÎÏÑÒÓÔÕÖØÙÚÛ !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_"
    "`abcdefghijklmnopqrstuvwxyz{|}~ÜÝßàáâãäåæçèéêëìíîïñòóôõöøùúûüýÿĄąĆćČčĎďĘęĚěĞğİıŁłŃńŇňŐőŒœŘřŚśŞşŠšŤťŮůŰűŸŹźŻżŽž"
    "ЄБГДЖЗИЙЛПУФЦЧШЩЪЫЬЭЮЯбвгджзийклмнптфцчшщъыьэюяєҐґ"
)
HUFFMAN_TREE = (
    "DABJpEVBbshQxSnzx0lL5OtsJId3Bvro0jXGqkpU1x8Ec5ucyo12IHBRGBxt9PzF7qlksPh2pwlEnB9PvUaCQm+qJPBGW/xSrREi"
    "7ubI0vChyAAdBls7tXeOx5umH8xsKlQw2HtCzt34a/IAE5T1t/aPT6n25Z+snT2BIOx+IRRs8oEctSy1dQjadt4/iRp+3l6ybUUD"
    "z9RnNgrtTLB/Uehoa//V5n42QhzPFTgtdYR9idSOvkYNBF/LG6PZOr7mx1TCAi0MuQz3FsMtJcuDXfk8FmNXl+CEPiCBahMVbyRM"
    "GtjpE78rnyAc3gHryv/O/uPwLZ7FvrRdbnRxC5kby7r00+iaBhV7ioTszeasUrKZMzk3SkBbbJeTh+iJQENIXje0k4j39JQJ9WRI"
    "TyaGblUzEvDn6zGKlpia2lNHK5A="
)
HOST_GAPS = (0.2, 0.5, 1)
ATTEMPTS = len(HOST_GAPS)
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
        return raw.decode("cp1252", "replace").replace("\ufffd", "") if protocol in PARSERS else raw.decode("latin-1")


def clean(text, colours=True):
    if colours:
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


def parse_pairs(data, protocol):
    body = data[5:]
    fields = {}
    for key in ("hostname", "gamever", "maxplayers", "hostport"):
        found = re.search(rb"(?:^|\x00)" + key.encode() + rb"\x00([^\x00]*)\x00", body)
        if found:
            fields[key] = decode(found.group(1), protocol)
    return fields


def parse_thefront(data, protocol):
    found = re.search(rb"\x00ServerName_s\x00([^\x00]*)\x00", data)
    return {"hostname": decode(found.group(1), protocol)} if found else {}


def cube_int(data, pos):
    if data[pos] == 0x80:
        return struct.unpack_from("<h", data, pos + 1)[0], pos + 3
    if data[pos] == 0x81:
        return struct.unpack_from("<i", data, pos + 1)[0], pos + 5
    return struct.unpack_from("<b", data, pos)[0], pos + 1


def cube_text(data, pos):
    raw, _, _ = data[pos:].partition(b"\x00")
    return raw, pos + len(raw) + 1


def cube_name(raw):
    text = "".join(CUBE_CHARS[b] for b in raw)
    return re.sub(r"\f(\[[^\]]*\]|\([^)]*\)|.)?", "", text)


def parse_cube(data, protocol):
    pos = data.index(b"\x01") + 1
    if protocol == "sauerbraten":
        _, pos = cube_int(data, pos)
        count, pos = data[pos], pos + 1
        attributes = []
        for _ in range(count):
            value, pos = cube_int(data, pos)
            attributes.append(value)
        _, pos = cube_text(data, pos)
        name, _ = cube_text(data, pos)
        maximum = attributes[4 if count >= 11 else 3]
        return {"hostname": cube_name(name), "maxplayers": str(maximum)}
    if protocol == "tesseract":
        _, pos = cube_int(data, pos)
        _, pos = cube_int(data, pos)
        maximum, pos = cube_int(data, pos)
        count, pos = data[pos], pos + 1
        for _ in range(count):
            _, pos = cube_int(data, pos)
        _, pos = cube_text(data, pos)
        name, _ = cube_text(data, pos)
        return {"hostname": cube_name(name), "maxplayers": str(maximum)}
    for _ in range(4):
        _, pos = cube_int(data, pos)
    _, pos = cube_text(data, pos)
    name, pos = cube_text(data, pos)
    maximum, _ = cube_int(data, pos)
    return {"hostname": re.sub(r"\f.", "", decode(name, protocol)), "maxplayers": str(maximum)}


def parse_tribes(data, protocol):
    pos, strings = 4, []
    for _ in range(3):
        strings.append(data[pos + 1 : pos + 1 + data[pos]])
        pos += 1 + data[pos]
    return {"hostname": decode(strings[2], protocol), "maxplayers": str(data[pos + 3]), "version": decode(strings[1], protocol)}


def parse_tribes2(data, protocol):
    pos = 6
    pos += 1 + data[pos] + 12
    return {"hostname": decode(data[pos + 1 : pos + 1 + data[pos]], protocol)}


def parse_chocolatedoom(data, protocol):
    version, _, rest = data[2:].partition(b"\x00")
    name = rest[5:].partition(b"\x00")[0]
    return {"hostname": decode(name, protocol), "maxplayers": str(rest[2]), "version": decode(version, protocol)}


def parse_odamex(data, protocol):
    fields = {}
    name = re.search(rb"sv_hostname\x00[\x05\x06]([^\x00]*)\x00", data)
    if name:
        fields["hostname"] = decode(name.group(1), protocol)
    maximum = re.search(rb"sv_maxclients\x00\x02(.)", data, re.S)
    if maximum:
        fields["maxplayers"] = str(maximum.group(1)[0])
    return fields


def huffman_tree():
    raw = base64.b64decode(HUFFMAN_TREE)
    bits = iter("".join(f"{b:08b}" for b in raw))

    def node():
        if next(bits) == "0":
            return node(), node()
        return int("".join(next(bits) for _ in range(8)), 2)

    return node()


def unpack_huffman(data):
    if data[0] == 0xFF:
        return data[1:]
    tree = huffman_tree()
    out, node = bytearray(), tree
    for i in range((len(data) - 1) * 8 - data[0]):
        node = node[data[1 + i // 8] >> (i % 8) & 1]
        if isinstance(node, int):
            out.append(node)
            node = tree
    return bytes(out)


def parse_zandronum(data, protocol):
    body = unpack_huffman(data)
    if struct.unpack_from("<I", body)[0] != 5660023:
        return {}
    version, _, rest = body[8:].partition(b"\x00")
    flags = struct.unpack_from("<I", rest)[0]
    if flags != 0x21:
        return {}
    name, _, rest = rest[4:].partition(b"\x00")
    text = re.sub(r"\x1c(\[[^\]]*\]|.)?", "", decode(name, protocol))
    return {"hostname": text, "maxplayers": str(rest[0]), "version": decode(version, protocol).split("-", 1)[0]}


def parse_vcmp(data, protocol):
    version = data[11:23].rstrip(b"\x00")
    _, _, maximum, length = struct.unpack_from("<BHHI", data, 23)
    return {"hostname": decode(data[32 : 32 + length], protocol), "maxplayers": str(maximum), "version": decode(version, protocol)}


def parse_warband(data, protocol):
    fields = {}
    text = decode(data, protocol)
    for tag, key in (("Name", "hostname"), ("MaxNumberOfPlayers", "maxplayers"), ("MultiplayerVersionNo", "version")):
        found = re.search(rf"<{tag}>([^<]*)</{tag}>", text)
        if found:
            fields[key] = html.unescape(found.group(1))
    return fields


def parse_eldewrito(data, protocol):
    info = json.loads(data.partition(b"\r\n\r\n")[2])
    return {"hostname": str(info.get("name") or ""), "maxplayers": str(info.get("maxPlayers") or ""), "version": str(info.get("eldewritoVersion") or "")}


PARSERS = {
    "thefront": parse_thefront,
    "assaultcube": parse_cube,
    "chocolatedoom": parse_chocolatedoom,
    "eldewrito": parse_eldewrito,
    "gamespy2": parse_pairs,
    "gamespy3": parse_pairs,
    "odamex": parse_odamex,
    "sauerbraten": parse_cube,
    "tesseract": parse_cube,
    "tribes": parse_tribes,
    "tribes2": parse_tribes2,
    "vcmp": parse_vcmp,
    "warband": parse_warband,
    "zandronum": parse_zandronum,
}


def parse(data, protocol):
    if protocol in PARSERS:
        try:
            fields = PARSERS[protocol](data, protocol)
        except (ValueError, IndexError, struct.error):
            return None
    elif protocol in ("goldsrc", "source"):
        fields = parse_a2s(data)
    elif protocol == "doom3":
        fields = parse_doom3(data, protocol)
    else:
        fields = keyvalues(decode(data, protocol))
    name = next((clean(fields[k], protocol not in PARSERS) for k in NAME_KEYS if fields.get(k)), "")
    maximum = next((number(fields[k]) for k in MAX_KEYS if number(fields.get(k))), "")
    version = next((clean(fields[k])[:40] for k in VERSION_KEYS if fields.get(k)), "")
    gameport = number(fields.get("hostport")) if protocol in ("gamespy", "gamespy3") else ""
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


class Limiter:
    def __init__(self, rate):
        self.gap = 1 / rate
        self.next = 0.0

    async def wait(self, due):
        now = time.monotonic()
        at = max(now, due, self.next)
        self.next = at + self.gap
        if at - now > 0.005:
            await asyncio.sleep(at - now)


def paced(addresses):
    turns = {}
    out = []
    for address in addresses:
        host = address.rpartition(":")[0]
        turns[host] = turns.get(host, -1) + 1
        out.append((turns[host], address))
    return sorted(out)


async def scan(protocol, addresses, limiter, wait, deadline):
    loop = asyncio.get_running_loop()
    transport, collector = await loop.create_datagram_endpoint(Collector, local_addr=("0.0.0.0", 0))
    query = QUERIES[protocol]
    offset = QUERY_OFFSETS.get(protocol, 0)
    results, challenges, asked = {}, {}, {}
    sent = 0
    try:
        for attempt in range(ATTEMPTS):
            pending = [a for a in addresses if a not in results]
            if not pending or time.monotonic() > deadline:
                break
            started = time.monotonic()
            for turn, address in paced(pending):
                await limiter.wait(started + turn * HOST_GAPS[attempt])
                if time.monotonic() > deadline:
                    break
                host, _, port = address.rpartition(":")
                port = int(port) + offset
                payload = query(host, port) if callable(query) else query + challenges.get(address, CHALLENGES.get(protocol, b""))
                try:
                    transport.sendto(payload, (host, port))
                    sent += 1
                    asked[address] = asked.get(address, 0) + 1
                except OSError:
                    pass
            await asyncio.sleep(wait)
            for address in pending:
                host, _, port = address.rpartition(":")
                packets = collector.replies.pop(f"{host}:{int(port) + offset}", None)
                if not packets:
                    continue
                if protocol in CHALLENGES and packets[-1][4:5] == b"A":
                    challenges[address] = packets[-1][5:9]
                    continue
                parsed = parse(b"".join(packets), protocol)
                results[address] = parsed or ("", "", "", "")
    finally:
        transport.close()
    silent = {a for a, n in asked.items() if n == ATTEMPTS and a not in results and a not in challenges}
    return results, silent, sent


async def fetch(address):
    host, _, port = address.rpartition(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    try:
        writer.write(f"GET / HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\n\r\n".encode())
        data = b""
        while len(data) < 65536:
            chunk = await reader.read(8192)
            if not chunk:
                break
            data += chunk
            head, gap, body = data.partition(b"\r\n\r\n")
            length = re.search(rb"(?i)\ncontent-length: *(\d+)", head)
            if gap and length and len(body) >= int(length.group(1)):
                break
        return data
    finally:
        writer.close()


async def scan_web(protocol, addresses, limiter, wait, deadline):
    results, asked = {}, {}
    slots = asyncio.Semaphore(40)

    async def ask(address):
        async with slots:
            if time.monotonic() > deadline:
                return
            await limiter.wait(0)
            asked[address] = asked.get(address, 0) + 1
            try:
                parsed = parse(await asyncio.wait_for(fetch(address), 6), protocol)
            except (OSError, asyncio.TimeoutError, ValueError):
                return
            if parsed:
                results[address] = parsed

    for attempt in range(ATTEMPTS):
        await asyncio.gather(*(ask(a) for a in addresses if a not in results))
    silent = {a for a, n in asked.items() if n == ATTEMPTS and a not in results}
    return results, silent, sum(asked.values())


async def scan_all(wanted, rate, wait, deadline):
    limiter = Limiter(rate)

    async def one(protocol):
        started = time.monotonic()
        run = scan_web if protocol in WEB_PROTOCOLS else scan
        found, silent, sent = await run(protocol, sorted(wanted[protocol]), limiter, wait, deadline)
        named = sum(1 for r in found.values() if r[0])
        print(f"{protocol}: {len(wanted[protocol])} servers, {sent} queries, {len(found)} answered, {named} named, {time.monotonic() - started:.0f}s", file=sys.stderr)
        return found, silent

    protocols = sorted(wanted)
    done = await asyncio.gather(*(one(p) for p in protocols), return_exceptions=True)
    for protocol, outcome in zip(protocols, done):
        if isinstance(outcome, BaseException):
            print(f"{protocol}: scan failed: {outcome!r}", file=sys.stderr)
    return {p: r for p, r in zip(protocols, done) if not isinstance(r, BaseException)}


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
            game = games.get(entry)
            protocol = GAME_PROTOCOLS.get(game)
            if not protocol and not os.path.exists(path[:-4] + ".info"):
                protocol = PROBE_PROTOCOLS.get((probe or {}).get("type"))
            if not protocol or not os.path.exists(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as a:
                addresses = {x.strip() for x in a if public(x.strip())}
            if addresses:
                files[path] = (protocol, addresses, game)
    wanted = {}
    for protocol, addresses, _ in files.values():
        wanted.setdefault(protocol, set()).update(addresses)
    started = time.monotonic()
    deadline = started + budget
    results = asyncio.run(scan_all(wanted, rate, wait, deadline))
    replied = {game for protocol, addresses, game in files.values() if addresses & results.get(protocol, ({}, set()))[0].keys()}
    joinable = {}
    for protocol, addresses, game in files.values():
        found = results.get(protocol, ({}, set()))[0]
        ports = joinable.setdefault(game, set())
        ports.update(f"{a.rpartition(':')[0]}:{found[a][2]}" for a in addresses if a in found and found[a][2])
    for path, (protocol, addresses, game) in files.items():
        found, silent = results.get(protocol, ({}, set()))
        rows = ["\t".join((a,) + found[a]) for a in sorted(addresses) if a in found and any(found[a])]
        if rows:
            info = path[:-4] + ".info"
            known = ""
            if protocol == "thefront" and os.path.exists(info):
                with open(info, encoding="utf-8", errors="replace") as current:
                    known = current.read()
            with open(info, "w" if known else "a", encoding="utf-8") as out:
                out.write("\n".join(rows) + "\n" + known)
        quiet = sorted((addresses & silent) - joinable[game]) if game in replied and protocol != "thefront" else []
        if quiet:
            with open(path[:-4] + ".silent", "w", encoding="utf-8") as out:
                out.write("\n".join(quiet) + "\n")
    print(f"Scan took {time.monotonic() - started:.0f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"Server scan failed: {exc}", file=sys.stderr)
        sys.exit(0)

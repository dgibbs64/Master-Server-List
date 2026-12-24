import datetime
import gzip
import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import shutil
import subprocess  # nosec B404 - Tests execute repository scripts with argument lists.
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
TIMEOUT = shutil.which("timeout")
if not BASH or not TIMEOUT:
    raise RuntimeError("Probe tests require bash and timeout")


class Master(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, mode="list", activate=True, host="127.0.0.1", port=0, push=False):
        self.mode = mode
        self.push = push
        self.requests = []
        self.raw_requests = []
        super().__init__((host, port), Handler, bind_and_activate=False)
        self.server_bind()
        self.port = self.server_address[1]
        if activate:
            self.start()

    def start(self):
        self.server_activate()
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        if hasattr(self, "thread"):
            self.shutdown()
        self.server_close()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        if self.server.push:
            self.request.sendall(b"\\basic\\\\secure\\" + self.server.mode)
            return
        self.request.sendall(b"\\basic\\\\secure\\ABCDEF")
        data = b""
        try:
            while data.count(b"\\final\\") < 2:
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                data += chunk
        except (TimeoutError, ConnectionError):
            return
        game = data.split(b"\\gamename\\")[1].split(b"\\")[0].decode()
        self.server.raw_requests.append(data)
        self.server.requests.append((self.request.getsockname()[0], game, time.monotonic()))
        if isinstance(self.server.mode, bytes):
            self.request.sendall(self.server.mode)
        elif self.server.mode == "reject":
            self.request.sendall(b"\\fatal\\1\\error\\Validation error")
        elif self.server.mode == "empty":
            self.request.sendall(b"\\final\\")
        else:
            self.request.sendall(b"\\ip\\192.0.2.1:27960\\final\\")


class SteamApi(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, status=200, body=None, encoding=None):
        self.status = status
        self.body = body
        self.encoding = encoding
        self.queries = []
        super().__init__(("127.0.0.1", 0), SteamHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()

    @property
    def url(self):
        return "http://127.0.0.1:%d/IGameServersService/GetServerList/v1/" % self.server_address[1]


class SteamHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.reply({"method": ["POST"]})

    def do_GET(self):
        self.reply(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query))

    def reply(self, query):
        self.server.queries.append(query)
        payload = self.server.body(query) if callable(self.server.body) else self.server.body
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        if self.server.encoding:
            self.send_header("Content-Encoding", self.server.encoding)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class QuakeMaster(socketserver.ThreadingUDPServer):
    daemon_threads = True

    def __init__(self, lists):
        self.lists = lists
        self.versions = []
        super().__init__(("127.0.0.1", 0), QuakeHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()


class QuakeHandler(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        version = int(data.split(b" ")[1])
        self.server.versions.append(version)
        records = b"".join(b"\\" + bytes(int(part) for part in ip.split(".")) + port.to_bytes(2, "big") for ip, port in self.server.lists.get(version, []))
        sock.sendto(b"\xff\xff\xff\xffgetserversResponse" + records + b"\\EOF", self.client_address)


def quake_entry(port, protocol):
    return {"host": "127.0.0.1", "port": port, "probe": {"type": "getservers", "port": port, "protocol": protocol}, "status": "no-response", "last_seen": "2020-01-01"}


def steam_filter_api(servers):
    def matches(server, filter_text):
        parts = filter_text.split("\\")[1:]
        pairs = list(zip(parts[0::2], parts[1::2]))
        negate = 0
        for key, value in pairs:
            if key == "nor":
                negate = int(value)
                continue
            if key == "map":
                hit = server.get("map") == value
            elif key == "name_match":
                hit = server.get("name", "").lower().startswith(value.rstrip("*").lower())
            else:
                hit = key == "appid" or bool(server.get(key)) == (value == "1")
            if negate:
                negate -= 1
                hit = not hit
            if not hit:
                return False
        return True

    def respond(query):
        limit = int(query["limit"][0])
        found = [s for s in servers if matches(s, query["filter"][0])]
        return {"response": {"servers": [{"addr": s["addr"], **{k: s[k] for k in ("map", "name") if k in s}} for s in found[:limit]]}}

    return respond


def steam_entry(appid=730):
    return {"host": "127.0.0.1", "port": None, "probe": {"type": "steam", "appid": appid}, "status": "online", "last_seen": "2020-01-01", "servers": 5}


def ut_string(text):
    return bytes([len(text) + 1]) + text.encode() + b"\0"


def ut_frame(payload):
    return len(payload).to_bytes(4, "little") + payload


class UT2004Master(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, servers, approve=True):
        self.servers = servers
        self.approve = approve
        self.requests = []
        super().__init__(("127.0.0.1", 0), UT2004Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()


class UT2004Handler(socketserver.BaseRequestHandler):
    def read_frame(self):
        size = int.from_bytes(self.request.recv(4, socket.MSG_WAITALL), "little")
        return self.request.recv(size, socket.MSG_WAITALL)

    def handle(self):
        self.request.settimeout(3)
        self.request.sendall(ut_frame(ut_string("CHALLENGE")))
        self.server.requests.append(self.read_frame())
        if not self.server.approve:
            self.request.sendall(ut_frame(ut_string("DENIED")))
            return
        self.request.sendall(ut_frame(ut_string("APPROVED") + (3).to_bytes(4, "little")))
        self.read_frame()
        self.request.sendall(ut_frame(ut_string("VERIFIED")))
        self.server.requests.append(self.read_frame())
        self.request.sendall(ut_frame(len(self.server.servers).to_bytes(4, "little") + b"\1"))
        for ip, port in self.server.servers:
            entry = bytes(int(part) for part in ip.split(".")) + port.to_bytes(2, "little") + (port + 1).to_bytes(2, "little")
            entry += ut_string("Server") + ut_string("DM-Rankin") + ut_string("xDeathMatch") + bytes([2, 16]) + (32).to_bytes(4, "little") + ut_string("Skilled")
            self.request.sendall(ut_frame(entry))


def ut2004_entry(port):
    return {"host": "127.0.0.1", "port": port, "probe": {"type": "ut2004", "port": port, "label": "UT2004"}, "status": "no-response", "last_seen": "2020-01-01"}


def entry(host, port, game):
    return {"host": host, "port": 27900, "probe": {"type": "gamespy", "port": port, "gamename": game, "key": "ABCDEF"}, "status": "no-response", "last_seen": "2020-01-01", "check_error": "old-error"}


class CheckTests(unittest.TestCase):
    def run_check(self, masters, on_line=None, **settings):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "servers.json"
            path.write_text(json.dumps({"games": [{"name": "Fixture", "masters": masters}]}))
            env = {**os.environ, "MASTER_MIN_INTERVAL": "0", "MASTER_RETRY_DELAY": "0", "ADDRESS_DIR": str(Path(folder) / "addresses"), "NO_PROXY": "*", **settings}
            # All arguments are fixed executables, repository paths or temporary fixtures.
            process = subprocess.Popen([TIMEOUT, "30", BASH, str(ROOT / "scripts/check.sh"), str(path)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, universal_newlines=True)  # nosec B603
            lines = []
            for line in process.stderr:
                lines.append(line)
                if on_line:
                    on_line(line)
            process.stderr.close()
            process.wait(timeout=30)
            self.assertEqual(process.returncode, 0, "".join(lines))
            index = (Path(folder) / "addresses/index.tsv").read_text()
            addresses = {name.name: name.read_text() for name in (Path(folder) / "addresses").glob("*.txt")}
            return json.loads(path.read_text())["games"][0]["masters"], "".join(lines), index, addresses

    def test_hosts_are_checked_in_parallel_and_zero_is_online(self):
        server = Master(mode="empty")
        self.addCleanup(server.close)
        other = Master(mode="empty", host="127.0.0.2", port=server.port)
        self.addCleanup(other.close)
        other.requests = server.requests
        masters = [entry(host, server.port, game) for host in ["127.0.0.1", "127.0.0.2"] for game in ["a", "b"]]
        result, _, _, _ = self.run_check(masters, MASTER_MIN_INTERVAL="2")
        by_host = {host: [(game, at) for h, game, at in server.requests if h == host] for host in ["127.0.0.1", "127.0.0.2"]}
        self.assertEqual({host: [game for game, _ in seen] for host, seen in by_host.items()}, {"127.0.0.1": ["a", "b"], "127.0.0.2": ["a", "b"]})
        self.assertLess(abs(by_host["127.0.0.1"][0][1] - by_host["127.0.0.2"][0][1]), 1.0)
        self.assertTrue(all(seen[1][1] - seen[0][1] >= 1.5 for seen in by_host.values()))
        self.assertTrue(all(m["status"] == "online" and m["servers"] == 0 and "check_error" not in m for m in result))

    def test_master_interval_slows_only_that_host(self):
        server = Master(mode="empty")
        self.addCleanup(server.close)
        other = Master(mode="empty", host="127.0.0.2", port=server.port)
        self.addCleanup(other.close)
        other.requests = server.requests
        slow = [dict(entry("127.0.0.1", server.port, game), interval=2) for game in ["a", "b"]]
        fast = [entry("127.0.0.2", server.port, game) for game in ["a", "b"]]
        self.run_check(slow + fast, MASTER_MIN_INTERVAL="0")
        times = {host: [at for h, _, at in server.requests if h == host] for host in ["127.0.0.1", "127.0.0.2"]}
        self.assertGreaterEqual(times["127.0.0.1"][1] - times["127.0.0.1"][0], 1.5)
        self.assertLess(times["127.0.0.2"][1] - times["127.0.0.2"][0], 1.0)

    def test_per_run_budget_checks_the_longest_unchecked_first(self):
        server = Master(mode="empty")
        self.addCleanup(server.close)
        checked = {"a": "2026-01-03", "b": "2026-01-02", "c": None, "d": "2026-01-01"}
        masters = []
        for game, when in checked.items():
            master = dict(entry("127.0.0.1", server.port, game), per_run=2)
            if when:
                master["last_checked"] = when
            masters.append(master)
        result, log, _, _ = self.run_check(masters)
        self.assertEqual(sorted(game for _, game, _ in server.requests), ["c", "d"])
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        by_game = {m["probe"]["gamename"]: m for m in result}
        self.assertEqual((by_game["c"]["status"], by_game["c"]["last_checked"]), ("online", today))
        self.assertEqual((by_game["d"]["status"], by_game["d"]["last_checked"]), ("online", today))
        self.assertEqual(by_game["a"], masters[0])
        self.assertEqual(by_game["b"], masters[1])
        self.assertIn("budget-spent", log)

    def test_failed_queries_and_retries_use_the_budget(self):
        server = Master(mode="reject")
        self.addCleanup(server.close)
        masters = [dict(entry("127.0.0.1", server.port, game), per_run=2) for game in ["a", "b", "c"]]
        result, _, _, _ = self.run_check(masters)
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(sum("last_checked" in m for m in result), 2)

    def test_checked_entries_record_the_date(self):
        server = Master(mode="empty")
        self.addCleanup(server.close)
        result, _, _, _ = self.run_check([entry("127.0.0.1", server.port, "a")])
        self.assertEqual(result[0]["last_checked"], datetime.datetime.now(datetime.timezone.utc).date().isoformat())

    def test_one_worker_still_checks_every_host(self):
        server = Master(mode="empty")
        self.addCleanup(server.close)
        other = Master(mode="empty", host="127.0.0.2", port=server.port)
        self.addCleanup(other.close)
        other.requests = server.requests
        masters = [entry(host, server.port, "a") for host in ["127.0.0.1", "127.0.0.2"]]
        result, _, _, _ = self.run_check(masters, MASTER_WORKERS="1")
        self.assertEqual(sorted(host for host, _, _ in server.requests), ["127.0.0.1", "127.0.0.2"])
        self.assertTrue(all(m["status"] == "online" for m in result))

    def test_later_pass_recovers_cached_endpoint_and_indexes_both_lists(self):
        server = Master(activate=False)
        self.addCleanup(server.close)
        started = False

        def recover(line):
            nonlocal started
            if "attempt=1/3" in line and "connection-failed" in line and not started:
                started = True
                server.start()

        result, log, index, addresses = self.run_check([entry("127.0.0.1", server.port, game) for game in ["a", "b"]], on_line=recover, MASTER_RETRY_DELAY="1")
        self.assertIn("cached-endpoint-failure", log)
        self.assertIn("attempt=2/3", log)
        self.assertTrue(all(m["status"] == "online" and m["servers"] == 1 for m in result))
        self.assertEqual(len(index.splitlines()), 2)
        self.assertEqual(len(addresses), 2)
        self.assertTrue(all(text == "192.0.2.1:27960\n" for text in addresses.values()))
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        self.assertTrue(all(m["last_seen"] == today for m in result))

    def test_validation_failure_is_not_a_connection_failure(self):
        server = Master(mode="reject")
        self.addCleanup(server.close)
        result, log, _, _ = self.run_check([entry("127.0.0.1", server.port, "a")])
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(result[0]["check_error"], "validation-rejected")
        self.assertEqual(result[0]["last_seen"], "2020-01-01")
        self.assertIn("Validation error", log)
        self.assertNotIn("cached-endpoint-failure", log)

    def test_same_ip_aliases_share_a_cooldown(self):
        server = Master()
        self.addCleanup(server.close)
        self.run_check([entry("127.0.0.1", server.port, "a"), entry("localhost", server.port, "b")], MASTER_MIN_INTERVAL="2")
        self.assertEqual(len(server.requests), 2)
        self.assertGreaterEqual(server.requests[1][2] - server.requests[0][2], 1.0)

    def test_transient_dns_failure_gets_a_later_retry(self):
        server = Master()
        self.addCleanup(server.close)
        with tempfile.TemporaryDirectory() as folder:
            wrapper = Path(folder) / "getent"
            counter = Path(folder) / "calls"
            counter.write_text("0")
            real_getent = shutil.which("getent")
            wrapper.write_text("#!/bin/sh\ncount=$(cat \"$DNS_CALLS\")\ncount=$((count + 1))\necho \"$count\" > \"$DNS_CALLS\"\n[ \"$count\" -gt 2 ] || exit 2\nexec " + real_getent + " \"$@\"\n")
            wrapper.chmod(0o755)
            result, log, _, _ = self.run_check([entry("127.0.0.1", server.port, "a")], PATH=folder + os.pathsep + os.environ["PATH"], DNS_CALLS=str(counter))
        self.assertIn("dns-resolution-failed", log)
        self.assertIn("attempt=2/3", log)
        self.assertEqual(result[0]["status"], "online")
        self.assertNotIn("check_error", result[0])
        self.assertEqual(len(server.requests), 1)

    def test_invalid_interval_does_not_modify_the_catalogue(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "servers.json"
            original = '{"games": []}'
            path.write_text(original)
            result = subprocess.run([BASH, str(ROOT / "scripts/check.sh"), str(path)], env={**os.environ, "MASTER_MIN_INTERVAL": "bad"}, capture_output=True, universal_newlines=True, timeout=3)  # nosec B603 - Fixed local script and temporary fixture.
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("non-negative integer", result.stderr)
            self.assertEqual(path.read_text(), original)

    def test_invalid_worker_count_does_not_modify_the_catalogue(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "servers.json"
            original = '{"games": []}'
            path.write_text(original)
            result = subprocess.run([BASH, str(ROOT / "scripts/check.sh"), str(path)], env={**os.environ, "MASTER_WORKERS": "0"}, capture_output=True, universal_newlines=True, timeout=3)  # nosec B603 - Fixed local script and temporary fixture.
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("MASTER_WORKERS", result.stderr)
            self.assertEqual(path.read_text(), original)

    def test_encrypted_lists_are_counted_and_indexed(self):
        fixture = ROOT / "tests/fixtures/vietcong-tk-enctype2.bin"
        server = Master(mode=fixture.read_bytes())
        self.addCleanup(server.close)
        master = entry("127.0.0.1", server.port, "vietcong")
        master["probe"].update(key="bq98mE", format="enctype2")
        result, _, index, addresses = self.run_check([master])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 57))
        self.assertIn(b"\\list\\cmp\\gamename\\", server.raw_requests[0])
        self.assertEqual(len(index.splitlines()), 1)
        self.assertEqual(len(next(iter(addresses.values())).splitlines()), 57)
        self.assertIn("143.177.195.34:15425\n", next(iter(addresses.values())))

    def test_pushed_encrypted_list_does_not_consume_cipher_bytes_as_challenge(self):
        fixture = ROOT / "tests/fixtures/vietcong-tk-enctype2.bin"
        server = Master(mode=fixture.read_bytes(), push=True)
        self.addCleanup(server.close)
        master = entry("127.0.0.1", server.port, "vietcong")
        master["probe"].update(key="bq98mE", format="enctype2", push=True)
        result, _, _, addresses = self.run_check([master])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 57))
        self.assertEqual(len(next(iter(addresses.values())).splitlines()), 57)

    def test_space_only_undying_key_is_preserved(self):
        server = Master()
        self.addCleanup(server.close)
        master = entry("127.0.0.1", server.port, "undying")
        master["probe"]["key"] = "      "
        result, _, _, addresses = self.run_check([master])
        self.assertEqual(result[0]["probe"]["key"], "      ")
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 1))
        self.assertIn(b"\\validate\\OdMXTIoM\\final\\", server.raw_requests[0])
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:27960\n")

    def test_duplicate_game_addresses_are_counted_once(self):
        server = Master(mode=b"\\ip\\192.0.2.1:27960\\ip\\192.0.2.1:27960\\final\\")
        self.addCleanup(server.close)
        result, _, _, addresses = self.run_check([entry("127.0.0.1", server.port, "undying")])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 1))
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:27960\n")

    def test_steam_list_is_counted_by_unique_address(self):
        api = SteamApi(body={"response": {"servers": [{"addr": "192.0.2.1:27015"}, {"addr": "192.0.2.2:27016"}, {"addr": "192.0.2.1:27015"}]}})
        self.addCleanup(api.close)
        result, _, _, addresses = self.run_check([steam_entry(730)], STEAM_API_KEY="test-key", STEAM_API_URL=api.url)
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 2))
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:27015\n192.0.2.2:27016\n")
        self.assertEqual(api.queries[0]["filter"], ["\\appid\\730"])
        self.assertEqual(api.queries[0]["key"], ["test-key"])

    def test_http_token_is_fetched_and_substituted_into_the_list_url(self):
        def respond(query):
            if "launcher" in query:
                return {"token": "abc 123"}  # nosec B105 - Fixture value, not a credential.
            return {"servers": [{"online": True}, {"online": False}, {"online": True}]} if query.get("token") == ["abc 123"] else {}

        api = SteamApi(body=respond)
        self.addCleanup(api.close)
        probe = {"type": "http", "token_url": api.url + "?launcher=v1", "url": api.url + "?token={token}", "jq": "[.servers[] | select(.online)] | length"}
        result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": probe, "status": "no-response"}])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 2))
        self.assertEqual(len(api.queries), 2)

    def run_relay(self, body, status=200):
        api = SteamApi(status=status, body=body)
        self.addCleanup(api.close)
        master = {"host": "127.0.0.1", "port": 27000, "probe": {"type": "qwquery", "port": 27000, "relay": True}, "status": "online", "servers": 5, "last_checked": "2020-01-01"}
        result, _, _, addresses = self.run_check([master], RELAY_URL="http://127.0.0.1:%d" % api.server_address[1])
        return result[0], addresses

    def test_relayed_list_is_counted_and_indexed(self):
        result, addresses = self.run_relay({"status": "online", "servers": ["192.0.2.1:27500", "192.0.2.2:27501"]})
        self.assertEqual((result["status"], result["servers"]), ("online", 2))
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:27500\n192.0.2.2:27501\n")

    def test_relayed_silent_master_is_no_response(self):
        result, _ = self.run_relay({"status": "no-response", "servers": []})
        self.assertEqual((result["status"], result["check_error"]), ("no-response", "no-reply"))

    def test_unavailable_relay_keeps_the_previous_status(self):
        for body, status in (({"error": "down"}, 503), ({"error": "unexpected"}, 200)):
            result, _ = self.run_relay(body, status)
            self.assertEqual((result["status"], result["servers"], result["last_checked"]), ("online", 5, "2020-01-01"))

    def test_blocked_http_reply_keeps_the_previous_status(self):
        for text, expected in (("addserver your.IP.is.banned 8411", 56), ("addserver 192.0.2.1 28763", 1)):
            api = SteamApi(body=text)
            self.addCleanup(api.close)
            probe = {"type": "http", "url": api.url, "jq": "[scan(\"addserver\")] | length", "blocked": "IP\\.is\\.banned"}
            result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": probe, "status": "online", "servers": 56}])
            self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", expected))

    def test_http_post_probe_sends_a_post(self):
        api = SteamApi(body=lambda query: "<server-info/><server-info/>" if query.get("method") == ["POST"] else "")
        self.addCleanup(api.close)
        probe = {"type": "http", "url": api.url, "pattern": "<server-info", "post": True}
        result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": probe}])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 2))

    def test_fivem_stream_counts_frames(self):
        def frame(data):
            return len(data).to_bytes(4, "little") + data
        for reply, expected in ((frame(b"one") + frame(b"second") + frame(b"x"), ("online", 3)), (frame(b"one") + b"\x09\0\0\0ab", ("no-response", None))):
            api = SteamApi(body=reply)
            self.addCleanup(api.close)
            result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": {"type": "fivem", "url": api.url}}])
            self.assertEqual((result[0]["status"], result[0].get("servers")), expected)

    def test_mta_list_is_decoded(self):
        def server(ip, port, name):
            data = bytes(reversed([int(part) for part in ip.split(".")])) + port.to_bytes(2, "big") + name
            return (len(data) + 2).to_bytes(2, "big") + data
        body = bytes([0, 0, 0, 2]) + bytes(12) + server("192.0.2.1", 22003, b"one") + server("192.0.2.2", 22004, b"second")
        for reply, expected in ((body, ("online", 2)), (b"<html>busy</html>", ("no-response", None))):
            api = SteamApi(body=reply)
            self.addCleanup(api.close)
            result, _, _, addresses = self.run_check([{"host": "127.0.0.1", "port": None, "probe": {"type": "mta", "url": api.url}}])
            self.assertEqual((result[0]["status"], result[0].get("servers")), expected)
        api = SteamApi(body=body)
        self.addCleanup(api.close)
        _, _, _, addresses = self.run_check([{"host": "127.0.0.1", "port": None, "probe": {"type": "mta", "url": api.url}}])
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:22003\n192.0.2.2:22004\n")

    def test_gzip_encoded_http_reply_is_decoded(self):
        api = SteamApi(body=gzip.compress(b'{"GET":[{"__rowId":"a"},{"__rowId":"b"}]}'), encoding="gzip")
        self.addCleanup(api.close)
        probe = {"type": "http", "url": [api.url], "pattern": '"__rowId"'}
        result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": probe}])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 2))

    def test_jj2_list_is_counted(self):
        class ListHandler(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.sendall(b"192.0.2.1:10052 local public ctf 1.24   100 [2/16] One\r\n192.0.2.2:10060 mirror private battle 1.24   50 [0/8] Two\r\n")
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), ListHandler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        result, _, _, addresses = self.run_check([{"host": "127.0.0.1", "port": server.server_address[1], "probe": {"type": "jj2", "port": server.server_address[1]}}])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 2))
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:10052\n192.0.2.2:10060\n")

    def test_http_url_list_counts_every_page(self):
        first = SteamApi(body="1.2.3.4:29900 5.6.7.8:29900")
        second = SteamApi(body="9.9.9.9:29900")
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        probe = {"type": "http", "url": [first.url, second.url], "pattern": "[0-9.]+:[0-9]+"}
        result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": probe}])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 3))

    def test_http_url_list_with_a_failed_page_is_no_response(self):
        first = SteamApi(body="1.2.3.4:29900")
        self.addCleanup(first.close)
        probe = {"type": "http", "url": [first.url, "http://127.0.0.1:9/missing"], "pattern": "[0-9.]+:[0-9]+"}
        result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": probe}])
        self.assertEqual(result[0]["status"], "no-response")

    def test_http_token_failure_is_no_response(self):
        api = SteamApi(body={"error": "no token"})
        self.addCleanup(api.close)
        probe = {"type": "http", "token_url": api.url, "url": api.url + "?token={token}", "jq": "length"}
        result, _, _, _ = self.run_check([{"host": "127.0.0.1", "port": None, "probe": probe, "status": "online"}])
        self.assertEqual((result[0]["status"], result[0].get("check_error")), ("no-response", "token-failed"))

    def test_steam_empty_response_is_online_with_zero(self):
        api = SteamApi(body={"response": {}})
        self.addCleanup(api.close)
        result, _, _, _ = self.run_check([steam_entry()], STEAM_API_KEY="test-key", STEAM_API_URL=api.url)
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 0))

    def test_steam_without_key_keeps_previous_status(self):
        api = SteamApi(body={"response": {}})
        self.addCleanup(api.close)
        result, log, _, _ = self.run_check([steam_entry()], STEAM_API_KEY="", STEAM_API_URL=api.url)
        self.assertEqual(result[0], steam_entry())
        self.assertEqual(api.queries, [])
        self.assertIn("no-api-key", log)

    def test_capped_steam_list_is_split_until_complete(self):
        servers = [
            {"addr": "192.0.2.1:27015", "noplayers": 1, "linux": 1, "dedicated": 1},
            {"addr": "192.0.2.2:27015", "noplayers": 1, "linux": 1},
            {"addr": "192.0.2.3:27015", "noplayers": 1},
            {"addr": "192.0.2.4:27015", "linux": 1},
            {"addr": "192.0.2.5:27015"},
        ]
        api = SteamApi(body=steam_filter_api(servers))
        self.addCleanup(api.close)
        result, _, _, addresses = self.run_check([steam_entry()], STEAM_API_KEY="test-key", STEAM_API_URL=api.url, STEAM_CAP="2", STEAM_SPLIT_AT="2")
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 5))
        self.assertNotIn("check_error", result[0])
        self.assertEqual(next(iter(addresses.values())).splitlines(), [s["addr"] for s in servers])
        filters = [q["filter"][0] for q in api.queries]
        self.assertIn("\\appid\\730\\noplayers\\1", filters)
        self.assertIn("\\appid\\730\\nor\\1\\noplayers\\1", filters)

    def test_steam_list_still_capped_after_every_split_is_partial(self):
        servers = [{"addr": "192.0.2.%d:27015" % n} for n in range(1, 4)]
        api = SteamApi(body=steam_filter_api(servers))
        self.addCleanup(api.close)
        result, _, _, _ = self.run_check([steam_entry()], STEAM_API_KEY="test-key", STEAM_API_URL=api.url, STEAM_CAP="2", STEAM_SPLIT_AT="2")
        self.assertEqual((result[0]["status"], result[0]["servers"], result[0]["check_error"]), ("online", 2, "partial-count"))

    def test_steam_list_split_by_map_when_flag_splits_do_not_help(self):
        servers = [{"addr": "192.0.2.%d:27015" % n, "map": m} for n, m in enumerate("AAABBC", 1)]
        api = SteamApi(body=steam_filter_api(servers))
        self.addCleanup(api.close)
        result, _, _, addresses = self.run_check([steam_entry()], STEAM_API_KEY="test-key", STEAM_API_URL=api.url, STEAM_CAP="4", STEAM_SPLIT_AT="4")
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 6))
        self.assertNotIn("check_error", result[0])
        self.assertEqual(next(iter(addresses.values())).splitlines(), [s["addr"] for s in servers])
        filters = [q["filter"][0] for q in api.queries]
        self.assertTrue(any(f.endswith("\\map\\A") for f in filters))
        self.assertTrue(any(f.endswith("\\nor\\2\\map\\A\\map\\B") for f in filters))

    def test_steam_flags_only_split_stops_before_maps(self):
        servers = [{"addr": "192.0.2.%d:27015" % n, "map": m} for n, m in enumerate("AAABBC", 1)]
        api = SteamApi(body=steam_filter_api(servers))
        self.addCleanup(api.close)
        master = steam_entry()
        master["probe"]["split"] = "flags"
        result, _, _, _ = self.run_check([master], STEAM_API_KEY="test-key", STEAM_API_URL=api.url, STEAM_CAP="4", STEAM_SPLIT_AT="4")
        self.assertEqual((result[0]["status"], result[0]["servers"], result[0]["check_error"]), ("online", 4, "partial-count"))
        self.assertFalse(any("\\map\\" in q["filter"][0] for q in api.queries))

    def test_capped_steam_map_is_split_by_name(self):
        servers = [{"addr": "192.0.2.%d:27015" % n, "map": "A", "name": name} for n, name in enumerate(["alpha", "Able", "bravo", "Bear", "#1"], 1)]
        api = SteamApi(body=steam_filter_api(servers))
        self.addCleanup(api.close)
        result, _, _, addresses = self.run_check([steam_entry()], STEAM_API_KEY="test-key", STEAM_API_URL=api.url, STEAM_CAP="4", STEAM_SPLIT_AT="4")
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 5))
        self.assertNotIn("check_error", result[0])
        self.assertEqual(sorted(next(iter(addresses.values())).splitlines()), sorted(s["addr"] for s in servers))
        filters = [q["filter"][0] for q in api.queries]
        self.assertTrue(any(f.endswith("\\map\\A\\name_match\\a*") for f in filters))

    def test_steam_rejected_key_is_no_response(self):
        api = SteamApi(status=403, body={})
        self.addCleanup(api.close)
        result, log, _, _ = self.run_check([steam_entry()], STEAM_API_KEY="bad-key", STEAM_API_URL=api.url)
        self.assertEqual((result[0]["status"], result[0]["check_error"]), ("no-response", "query-failed"))
        self.assertNotIn("bad-key", log)

    def test_protocol_list_counts_unique_servers_across_versions(self):
        master = QuakeMaster({68: [("192.0.2.1", 27960), ("192.0.2.2", 27960)], 43: [("192.0.2.3", 27960), ("192.0.2.1", 27960)]})
        self.addCleanup(master.close)
        result, _, _, addresses = self.run_check([quake_entry(master.server_address[1], [68, 67, 43])])
        self.assertEqual(sorted(master.versions), [43, 67, 68])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 3))
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:27960\n192.0.2.2:27960\n192.0.2.3:27960\n")
        self.assertEqual(result[0]["probe"]["protocol"], [68, 67, 43])

    def test_single_protocol_number_still_works(self):
        master = QuakeMaster({68: [("192.0.2.1", 27960)]})
        self.addCleanup(master.close)
        result, _, _, _ = self.run_check([quake_entry(master.server_address[1], 68)])
        self.assertEqual(master.versions, [68])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 1))

    def test_ut2004_list_is_counted_by_unique_address(self):
        master = UT2004Master([("192.0.2.1", 7777), ("192.0.2.2", 7787), ("192.0.2.1", 7777)])
        self.addCleanup(master.close)
        result, _, _, addresses = self.run_check([ut2004_entry(master.server_address[1])])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 2))
        self.assertNotIn("check_error", result[0])
        self.assertEqual(next(iter(addresses.values())), "192.0.2.1:7777\n192.0.2.2:7787\n")
        self.assertIn(ut_string("UT2K4CLIENT"), master.requests[0])
        self.assertEqual(master.requests[1], b"\0\0")

    def test_ut2004_empty_list_is_online_with_zero(self):
        master = UT2004Master([])
        self.addCleanup(master.close)
        result, _, _, _ = self.run_check([ut2004_entry(master.server_address[1])])
        self.assertEqual((result[0]["status"], result[0]["servers"]), ("online", 0))

    def test_ut2004_denied_client_is_a_validation_failure(self):
        master = UT2004Master([("192.0.2.1", 7777)], approve=False)
        self.addCleanup(master.close)
        result, _, _, _ = self.run_check([ut2004_entry(master.server_address[1])])
        self.assertEqual((result[0]["status"], result[0]["check_error"]), ("no-response", "validation-rejected"))

    def test_failed_checks_count_days_and_stop_at_three(self):
        server = Master(mode="reject")
        self.addCleanup(server.close)
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        masters = [
            dict(entry("127.0.0.1", server.port, "a"), last_checked="2020-01-01"),
            dict(entry("127.0.0.1", server.port, "b"), last_checked="2020-01-01", failed_checks=2),
            dict(entry("127.0.0.1", server.port, "c"), last_checked="2020-01-01", failed_checks=3),
            dict(entry("127.0.0.1", server.port, "d"), last_checked=today, failed_checks=1),
            dict(entry("127.0.0.1", server.port, "e"), last_checked="2020-01-01", status="online"),
        ]
        result, _, _, _ = self.run_check(masters)
        self.assertEqual([m["failed_checks"] for m in result], [2, 3, 3, 1, 1])

    def test_answer_clears_failed_checks(self):
        server = Master(mode="empty")
        self.addCleanup(server.close)
        result, _, _, _ = self.run_check([dict(entry("127.0.0.1", server.port, "a"), failed_checks=2)])
        self.assertEqual(result[0]["status"], "online")
        self.assertNotIn("failed_checks", result[0])

    def test_recheck_only_queries_entries_that_failed_today(self):
        server = Master(mode="empty")
        self.addCleanup(server.close)
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        masters = [
            dict(entry("127.0.0.1", server.port, "a"), status="online", last_checked=today),
            dict(entry("127.0.0.1", server.port, "b"), last_checked=today, failed_checks=1),
            dict(entry("127.0.0.1", server.port, "c"), last_checked="2020-01-01"),
        ]
        result, _, index, _ = self.run_check(masters, MASTER_RECHECK="1")
        self.assertEqual([game for _, game, _ in server.requests], ["b"])
        self.assertEqual([m["status"] for m in result], ["online", "online", "no-response"])
        self.assertNotIn("failed_checks", result[1])
        self.assertEqual(result[2], masters[2])
        self.assertEqual(len(index.splitlines()), 1)

    def test_empty_catalogue(self):
        result, _, index, addresses = self.run_check([])
        self.assertEqual((result, index, addresses), ([], "", {}))


if __name__ == "__main__":
    unittest.main()

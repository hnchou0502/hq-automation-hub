#!/usr/bin/env python3
"""runner 沙盒的本機白名單 CONNECT 代理（A11-001）。

為什麼有它：macOS 不允許巢狀 Seatbelt，所以「工人 Bash 無網路、CLI 本體有網路」做不到用兩層沙盒切；改成
整個卡片 CLI 行程的 Seatbelt `(deny network*)` 只准連 `localhost:<port>`，CLI 以 HTTPS_PROXY 走本代理，
代理只放行白名單主機（Anthropic API 網域）。工人的任何指令要連外都到不了（切片實測：python urllib ⇒ 403、datadog 遙測 ⇒ DENY、CLI 正常）。

硬規矩：只綁 127.0.0.1；白名單必填（沒有＝拒起）；只接 CONNECT；每個 CONNECT 一行日誌；連線數上限。
用法：runner_allow_proxy.py --port <n> --log <file> --allow anthropic.com --allow claude.com [--pidfile <f>]
自測：runner_allow_proxy.py --self-test（本機起代理，驗 405／403／白名單判定；不連外）
"""
import argparse
import asyncio
import os
import sys
import time

MAX_CONN = 64


def host_allowed(host, allowlist):
    h = (host or "").lower().rstrip(".")
    if not h or not allowlist:
        return False
    return any(h == a or h.endswith("." + a) for a in allowlist)


class Proxy:
    def __init__(self, port, logfile, allowlist):
        self.port, self.logfile = port, logfile
        self.allowlist = [a.lower().strip().lstrip(".") for a in allowlist if a.strip()]
        self.active = 0

    def log(self, line):
        try:
            with open(self.logfile, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
        except OSError:
            pass

    async def _pipe(self, r, w):
        try:
            while True:
                data = await r.read(65536)
                if not data:
                    break
                w.write(data); await w.drain()
        except Exception:        # noqa: BLE001
            pass
        finally:
            try: w.close()
            except Exception: pass   # noqa: BLE001

    async def handle(self, reader, writer):
        if self.active >= MAX_CONN:
            writer.close(); return
        self.active += 1
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
            except Exception:    # noqa: BLE001
                writer.close(); return
            line = head.split(b"\r\n", 1)[0].decode("latin1", "replace")
            parts = line.split()
            if len(parts) < 2 or parts[0] != "CONNECT":
                self.log(f"REJECT non-CONNECT {line[:80]!r}")
                writer.write(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n"); await writer.drain(); writer.close(); return
            host, _, port = parts[1].rpartition(":")
            if not host_allowed(host, self.allowlist):
                self.log(f"DENY {host}:{port}")
                writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n"); await writer.drain(); writer.close(); return
            try:
                r2, w2 = await asyncio.wait_for(asyncio.open_connection(host, int(port or 443)), timeout=15)
            except Exception as e:   # noqa: BLE001
                self.log(f"FAIL {host}:{port} {type(e).__name__}")
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n"); await writer.drain(); writer.close(); return
            self.log(f"ALLOW {host}:{port}")
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n"); await writer.drain()
            await asyncio.gather(self._pipe(reader, w2), self._pipe(r2, writer))
        finally:
            self.active -= 1

    async def serve(self, ready_cb=None):
        server = await asyncio.start_server(self.handle, "127.0.0.1", self.port)
        self.port = server.sockets[0].getsockname()[1]
        self.log(f"START port={self.port} allowlist={self.allowlist}")
        if ready_cb:
            ready_cb(self.port)
        async with server:
            await server.serve_forever()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--log", required=True)
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--pidfile")
    a = ap.parse_args(argv)
    if not a.allow:
        print("白名單必填（--allow <host-suffix>）；沒有白名單就不起代理（fail-closed）", file=sys.stderr); return 2
    px = Proxy(a.port, a.log, a.allow)

    def ready(port):
        if a.pidfile:
            with open(a.pidfile, "w") as f:
                f.write(f"{os.getpid()} {port}\n")
        print(f"PROXY_READY {port}", flush=True)
    try:
        asyncio.run(px.serve(ready))
    except KeyboardInterrupt:
        pass
    return 0


def _self_test():
    global host_allowed
    import socket, tempfile, threading
    logf = tempfile.mktemp(prefix="proxy-selftest-", suffix=".log")
    px = Proxy(0, logf, ["anthropic.com", "claude.com"])
    got = {}
    loop = asyncio.new_event_loop()

    def run():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(px.serve(lambda p: got.__setitem__("port", p)))
        except (RuntimeError, asyncio.CancelledError):
            pass                 # loop.stop() 收尾時的預期例外
    t = threading.Thread(target=run, daemon=True); t.start()
    for _ in range(100):
        if "port" in got: break
        time.sleep(0.02)
    port = got["port"]

    def req(raw):
        s = socket.create_connection(("127.0.0.1", port), timeout=5); s.sendall(raw)
        data = s.recv(200); s.close(); return data.decode("latin1", "replace").split("\r\n")[0]
    results = [
        ("非 CONNECT ⇒ 405", req(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"), "405"),
        ("白名單外 ⇒ 403", req(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n"), "403"),
        ("子網域也擋 ⇒ 403", req(b"CONNECT evil.anthropic.com.attacker.net:443 HTTP/1.1\r\n\r\n"), "403"),
    ]
    bad = 0
    for name, line, want in results:
        ok = want in line; bad += 0 if ok else 1
        print(f"  {'✅' if ok else '❌'} {name}：{line}")
    pure = [host_allowed("api.anthropic.com", ["anthropic.com"]), host_allowed("anthropic.com", ["anthropic.com"]),
            not host_allowed("notanthropic.com", ["anthropic.com"]), not host_allowed("anthropic.com.evil.net", ["anthropic.com"]),
            not host_allowed("x", []), host_allowed("API.Anthropic.COM.", ["anthropic.com"])]
    ok_pure = all(pure); bad += 0 if ok_pure else 1
    print(f"  {'✅' if ok_pure else '❌'} host_allowed 純函式六案：{pure}")
    # 牙齒：把 host_allowed 換成恆 True ⇒ example.com 變 200/502（不再 403）
    saved = host_allowed; host_allowed = lambda h, a: True
    line = req(b"CONNECT 127.0.0.1:1 HTTP/1.1\r\n\r\n")   # 連本機關閉的埠：放行後會 502（不是 403）
    host_allowed = saved
    tooth = "403" not in line; bad += 0 if tooth else 1
    print(f"  {'✅' if tooth else '❌'} 牙齒：白名單拿掉 ⇒ 不再 403（{line}）")
    loop.call_soon_threadsafe(loop.stop)
    try: os.remove(logf)
    except OSError: pass
    print(f"runner_allow_proxy self-test：{'全綠' if bad == 0 else str(bad) + ' 案失敗'}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(_self_test() if "--self-test" in sys.argv[1:] else main())

# -*- coding: utf-8 -*-
"""hq 儀表板迷你伺服器（stdlib only，Windows/Mac 皆可跑）。

做四件事：
  1. 啟動時先跑一次 scan.py 的 main()（產 data.json + hq.html + hq-office.html + hq-graph.html）
  2. 背景執行緒每 REFRESH_SEC 秒重掃一次（頁面每分鐘來抓 data.json 就會看到新資料）
  3. 起一個 HTTP 伺服器（預設 8123）服務 dashboard/ 目錄；`/` 轉到 `/hq.html`（v5 群島）
  4. GET /api/live＝即時小人（live.scan_live()，3 秒快取；唯讀，只有工具名＋簡短摘要，不含任何內容）

常駐：
  • 24/7 主機（Windows，2026-12-01 起）：Task Scheduler `HQ-dashboard`（登入即起、失敗重啟）帶 `--no-browser`
    （或環境變數 HQ_NO_BROWSER=1）跑——常駐模式不開瀏覽器。安裝腳本在 ops/windows-host/。
  • Mac：launchd/com.hq.dashboard.plist（2026-10-15 起停用，plist 留著）。
  之前只靠 session 手動起，session 結束伺服器就死（2026-09-05 事故）。
手機看法：預設只綁 127.0.0.1；tailnet 內的手機／Mac 走 `tailscale serve --bg 8123`（ops/windows-host/tailscale-serve.md）。
要直接開放所有網卡才設 HQ_BIND=0.0.0.0（會連同 Wi-Fi 上的人都看得到，不建議）。
安全界線：只 serve 本目錄靜態檔＋唯讀的 /api/live；唯一的寫入端點仍只有既有的 /api/allow（要通行碼）。
不做公網轉發——對外只走 Tailscale（tailnet 內）。
"""
import hmac
import http.server
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scan  # noqa: E402  （同目錄的掃描器；serve 只呼叫它，不重複實作）
import live  # noqa: E402  （同目錄的即時小人掃描器）

PORT = 8123
# 90 → 300（2026-12-01）：CLAUDE.md 資料地雷「每 90 秒全量重掃很傷機器」；scan_ai_activity 也改成增量了，
# 兩件事一起做。即時的部分改走 /api/live（3 秒快取），所以 data.json 慢一點沒差。
REFRESH_SEC = 300
LIVE_CACHE_SEC = 3.0

# ── 一鍵全允：唯一的寫入端點 ────────────────────────────────────────────────
# 這支伺服器原則上唯讀；只有下面這兩條路徑會寫東西，而且只寫一個檔、只寫一個到期時間。
# 認證＝通行碼（第一次啟動時產生，存在 ~/.claude/hq-dashboard-token，權限 600）。
# 想關掉這個功能：刪掉那個 token 檔並重開伺服器，端點就會一律回 503。
CLAUDE_DIR = Path.home() / ".claude"
STATE_FILE = CLAUDE_DIR / "hq-allow-state.json"
TOKEN_FILE = CLAUDE_DIR / "hq-dashboard-token"
MAX_MINUTES = 8 * 60                      # 單次最長 8 小時，防止手殘開成永久


def load_token() -> str:
    try:
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(18)
    try:
        CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(t + "\n", encoding="utf-8")
        os.chmod(TOKEN_FILE, 0o600)
    except OSError as e:
        print(f"[serve] ⚠️ 寫不了通行碼（{e}），一鍵全允會停用")
        return ""
    return t


TOKEN = ""


def read_state() -> dict:
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    until = st.get("until") or 0
    now = time.time()
    return {"on": now < until, "until": until, "now": now,
            "remaining_sec": max(0, int(until - now)), "max_minutes": MAX_MINUTES}


def write_state(minutes: int) -> dict:
    minutes = max(0, min(int(minutes), MAX_MINUTES))
    payload = {"until": (time.time() + minutes * 60) if minutes else 0,
               "set_at": time.time(), "by": "hq-dashboard", "minutes": minutes}
    CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE_FILE)           # 原子換檔，掛鉤不會讀到寫到一半的檔
    print(f"[serve] 一鍵全允 → {'開啟 ' + str(minutes) + ' 分鐘' if minutes else '關閉'}")
    return read_state()


# ── /api/live：即時小人（唯讀）────────────────────────────────────────────────
# 前端每 4 秒來抓；多個分頁／手機同時開也只掃一次：3 秒內重用上一份。鎖住「檢查＋重算」，
# 同時進來的請求排隊等同一份結果，不會一起去讀 transcript。
_live_lock = threading.Lock()
_live_cache = {"at": 0.0, "body": None}


def live_payload() -> bytes:
    with _live_lock:
        now = time.monotonic()
        if _live_cache["body"] is not None and now - _live_cache["at"] < LIVE_CACHE_SEC:
            return _live_cache["body"]
        try:
            data = live.scan_live()
        except Exception as e:          # scan_live 本身就 fail-soft；這層是再保險
            data = {"available": False, "agents": [], "error": type(e).__name__}
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        _live_cache["at"], _live_cache["body"] = now, body
        return body


def rescan_loop():
    while True:
        time.sleep(REFRESH_SEC)
        try:
            scan.main()
        except Exception as e:          # 儀表板掛了不如舊資料撐著：fail-soft
            print(f"[serve] 重掃失敗（沿用上次資料）：{e}")


class Handler(http.server.SimpleHTTPRequestHandler):
    # 群島前端是 ES module（islands/*.js）：瀏覽器對 module 嚴格檢查 MIME。Windows 的 mimetypes 會讀登錄檔，
    # 某些機器 .js 被註冊成 text/plain ⇒ 整個 3D 畫面載不起來。寫死，不看登錄檔。
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".js": "text/javascript", ".mjs": "text/javascript",
                      ".json": "application/json", ".html": "text/html", ".css": "text/css"}

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def log_message(self, *a):          # 靜音 access log，不然終端機被 60 秒一抓洗版
        pass

    def end_headers(self):              # data.json 不准被瀏覽器快取
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    # ── 一鍵全允端點 ──────────────────────────────────────────────────────
    def _api_auth(self) -> bool:
        """通行碼比對；用 compare_digest 免得被時間差猜出來。"""
        if not TOKEN:
            self._json(503, {"error": "通行碼不可用，一鍵全允已停用"})
            return False
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        given = (q.get("k") or [""])[0]
        if not hmac.compare_digest(given, TOKEN):
            self._json(403, {"error": "通行碼不對"})
            return False
        return True

    def _json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect_home(self):
        """`/` → `/hq.html`（帶著 query，?k=通行碼 才不會掉）。"""
        q = urllib.parse.urlparse(self.path).query
        self.send_response(302)
        self.send_header("Location", "/hq.html" + (("?" + q) if q else ""))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _reject_host(self) -> bool:
        if host_ok(self.headers.get("Host")):
            return False
        self._json(421, {"error": "這個網址不是 HQ 儀表板認得的主機名"})
        return True

    def do_GET(self):
        if self._reject_host():
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/allow":
            if self._api_auth():
                self._json(200, read_state())
            return
        if path == "/api/live":
            body = live_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()              # end_headers 會補 Cache-Control: no-store
            try:
                self.wfile.write(body)
            except ConnectionError:         # 前端 4 秒輪詢、分頁關掉／逾時先走了：不必噴 traceback
                pass
            return
        if path in ("/", ""):
            self._redirect_home()
            return
        super().do_GET()

    def do_HEAD(self):
        if self._reject_host():
            return
        if urllib.parse.urlparse(self.path).path in ("/", ""):
            self._redirect_home()
            return
        super().do_HEAD()

    def do_POST(self):
        """唯一的寫入動作：設定『全允開到什麼時候』。除此之外什麼都不接。"""
        if self._reject_host():
            return
        if urllib.parse.urlparse(self.path).path != "/api/allow":
            self._json(404, {"error": "no such endpoint"})
            return
        if not self._api_auth():
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
            minutes = int(body.get("minutes", 0))
        except Exception:
            self._json(400, {"error": "壞掉的請求"})
            return
        self._json(200, write_state(minutes))


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))      # 不真的送資料，只為了取本機對外介面 IP
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def tailscale_ip():
    """這台的 Tailscale IPv4（`tailscale ip -4`）；沒裝／沒登入／逾時＝None（啟動訊息就略過那行）。"""
    cands = ["tailscale"]
    if sys.platform == "win32":
        cands.append(os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe"))
    elif sys.platform == "darwin":
        cands.append("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    for exe in cands:
        try:
            r = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=5, **scan.NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            continue
        out = (r.stdout or "").strip()
        ip = out.splitlines()[0].strip() if r.returncode == 0 and out else ""
        if re.fullmatch(r"100\.\d{1,3}\.\d{1,3}\.\d{1,3}", ip):     # tailnet 位址都在 100.64.0.0/10
            return ip
    return None


# ── 對外面（2026-12-01 審查後改）──
# 預設只綁 127.0.0.1：手機／Mac 走 `tailscale serve --bg 8123`（tailnet 內、受 Tailscale ACL 管），不靠防火牆擋。
# 真的要直接綁所有網卡（例如 Mac 舊用法：同 Wi-Fi 手機看）才設 HQ_BIND=0.0.0.0。
BIND = os.environ.get("HQ_BIND", "127.0.0.1").strip() or "127.0.0.1"


class HQServer(http.server.ThreadingHTTPServer):
    """Windows 的 SO_REUSEADDR 允許第二個行程綁到別人正在 listen 的埠（審查實測：第二份 serve.py 綁得上、永遠收不到流量、
    卻照樣每 300 秒重掃）⇒ Windows 改用 SO_EXCLUSIVEADDRUSE，讓第二份真的拿到 10048、印訊息後 rc=0 退出。"""
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _refresh_allowed_hosts():
    """Host 標頭白名單（防 DNS rebinding：惡意網頁把自己的網域指到 127.0.0.1 再讀 /api/live）。"""
    hs = {"127.0.0.1", "localhost", "::1"}
    try:
        hs.add(socket.gethostname().lower())
    except OSError:
        pass
    ts = tailscale_ip()
    if ts:
        hs.add(ts)
    if BIND not in ("127.0.0.1", "localhost", "::1"):
        hs.add(lan_ip())
    _ALLOWED_HOSTS.clear()
    _ALLOWED_HOSTS.update(hs)


def host_ok(host) -> bool:
    if not host:
        return True                                   # HTTP/1.0 不帶 Host（curl -0）：沒有 rebinding 的問題
    h = host.strip().lower()
    if h.startswith("["):                             # [::1]:8123
        h = h[1:h.find("]")] if "]" in h else h
    elif h.count(":") == 1:
        h = h.split(":", 1)[0]
    return h in _ALLOWED_HOSTS or h.endswith(".ts.net") or h == "prodesk"


def no_browser() -> bool:
    return "--no-browser" in sys.argv[1:] or os.environ.get("HQ_NO_BROWSER", "").strip() not in ("", "0")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    global TOKEN
    TOKEN = load_token()
    # 先綁埠、再掃描：埠被占用（多半是 launchd 常駐那份）要立刻退出，
    # 不要先白花 3 秒掃一遍——KeepAlive 每 10 秒重拉一次時這差很多。
    try:
        srv = HQServer((BIND, PORT), Handler)
    except OSError as e:
        if e.errno in (48, 98, 10048):            # EADDRINUSE（mac / linux / windows）
            how = ("schtasks /End /TN HQ-dashboard 再 schtasks /Run /TN HQ-dashboard" if sys.platform == "win32"
                   else "launchctl kickstart -k gui/$(id -u)/com.hq.dashboard")
            print(f"[serve] ⚠️ 埠 {PORT} 已有伺服器在跑（多半是常駐那份）。"
                  f"直接開 http://127.0.0.1:{PORT}/hq.html 即可；要重啟常駐版：{how}")
            return 0
        raise
    _refresh_allowed_hosts()
    print(f"[serve] 綁在 {BIND}:{PORT}" + ("（只有本機；手機／Mac 用 tailscale serve，見 ops/windows-host/tailscale-serve.md）"
                                          if BIND in ("127.0.0.1", "localhost", "::1") else ""))
    print("[serve] 首次掃描…")
    try:
        scan.main()
    except Exception as e:              # 首掃失敗也照樣開門（沿用上次產物；背景重掃會再試）——常駐版不該因一次壞資料進入重啟迴圈
        print(f"[serve] ⚠️ 首次掃描失敗（沿用上次產物）：{type(e).__name__}: {e}")
    threading.Thread(target=rescan_loop, daemon=True).start()
    q = f"?k={TOKEN}" if TOKEN else ""
    url = f"http://127.0.0.1:{PORT}/hq.html{q}"
    print(f"[serve] 🏝️ HQ 群島開張（本機）：{url}")
    if BIND not in ("127.0.0.1", "localhost", "::1"):
        ts = tailscale_ip()
        if ts:
            print(f"[serve] 🔒 Tailscale（tailnet 內的手機／MacBook）：http://{ts}:{PORT}/hq.html{q}")
        print(f"[serve] 📱 區網（同 Wi-Fi／同熱點）：http://{lan_ip()}:{PORT}/hq.html{q}")
    if TOKEN:
        print("[serve] ↑ 網址後面那串是一鍵全允的通行碼；手機開過一次就會記住，之後開不帶碼的網址也行")
    print(f"[serve] 舊版辦公室：/hq-office.html；關係圖：/hq-graph.html；即時小人：/api/live")
    print(f"[serve] 每 {REFRESH_SEC} 秒自動重掃；" + ("常駐模式（不開瀏覽器）" if no_browser() else "關掉這個視窗＝關伺服器"))
    if not no_browser():
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("[serve] 收工")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Веб-сервер бота: API для браузерного расширения (Chrome MV3) со списком HTTPS-прокси.

Слушает 0.0.0.0:8088 внутри контейнера vpn-master (на хосте — 127.0.0.1:8088). Снаружи доступен через
reverse proxy бота (Caddy/Nginx) по https://<домен>/ — настраивается в «⚙️ Бот → 🌐 Веб-сервер».

Авторизация: Authorization: Bearer <ключ> (или X-Api-Key: <ключ>). Ключ — в боте, можно перевыпустить.
"""
import asyncio
import base64
import hmac
import json
import logging
import secrets
import ssl
import time
from datetime import datetime, timezone

from aiohttp import web

from . import crypto, db

log = logging.getLogger("webapi")
PORT = 8088
CHECK_EVERY = 300
STATUS: dict[int, dict] = {}  # proxy id → {"online", "latency_ms", "checked_at", "error"}


async def api_key() -> str:
    """Ключ API расширения (создаётся при первом обращении)."""
    raw = await db.setting("webapi_key")
    if raw:
        return crypto.dec(raw)
    k = "vmx_" + secrets.token_urlsafe(32)
    await db.set_setting("webapi_key", crypto.enc(k))
    return k


async def rotate_key() -> str:
    await db.set_setting("webapi_key", None)
    return await api_key()


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z") if ts else None


async def proxy_items(include_disabled: bool = False) -> list[dict]:
    out = []
    for p in await db.all_(db.ProxyServer):
        if not p.enabled and not include_disabled:
            continue
        st = STATUS.get(p.id, {})
        out.append({
            "id": p.id, "name": p.name, "country": (p.country or "").upper() or None,
            "scheme": "https", "host": p.domain, "port": p.port,
            "username": p.username, "password": crypto.dec(p.password_enc),
            "online": st.get("online"), "latency_ms": st.get("latency_ms"),
            "checked_at": _iso(st.get("checked_at")),
        })
    out.sort(key=lambda x: (x["online"] is False, x["latency_ms"] or 10 ** 6))
    return out


def pac(items: list[dict]) -> str:
    # без DIRECT в конце: если прокси упали, трафик не уходит мимо них (решает расширение)
    chain = "; ".join(f"HTTPS {x['host']}:{x['port']}" for x in items if x["online"] is not False) or "DIRECT"
    return ("function FindProxyForURL(url, host) {\n"
            "  if (isPlainHostName(host) || shExpMatch(host, \"localhost\") || shExpMatch(host, \"127.*\")) return \"DIRECT\";\n"
            f"  return \"{chain}\";\n}}\n")


# ------------------------------------------------------------------ проверка прокси
async def check_proxy(p: db.ProxyServer, timeout: float = 10) -> dict:
    """TLS к прокси (SNI = домен) → CONNECT www.gstatic.com:443 с Proxy-Authorization → ждём 200."""
    t0 = time.monotonic()
    try:
        ctx = ssl.create_default_context()
        r, w = await asyncio.wait_for(asyncio.open_connection(p.domain, p.port, ssl=ctx, server_hostname=p.domain), timeout)
        auth = base64.b64encode(f"{p.username}:{crypto.dec(p.password_enc)}".encode()).decode()
        w.write(f"CONNECT www.gstatic.com:443 HTTP/1.1\r\nHost: www.gstatic.com:443\r\n"
                f"Proxy-Authorization: Basic {auth}\r\n\r\n".encode())
        await w.drain()
        line = (await asyncio.wait_for(r.readline(), timeout)).decode(errors="replace").strip()
        w.close()
        ok = " 200" in line
        res = {"online": ok, "latency_ms": int((time.monotonic() - t0) * 1000), "error": None if ok else line[:120]}
    except Exception as e:  # noqa: BLE001
        res = {"online": False, "latency_ms": None, "error": f"{type(e).__name__}: {e}"[:200]}
    res["checked_at"] = time.time()
    STATUS[p.id] = res
    return res


async def checker_loop() -> None:
    while True:
        try:
            await asyncio.gather(*(check_proxy(p) for p in await db.all_(db.ProxyServer) if p.enabled))
        except Exception:  # noqa: BLE001
            log.exception("проверка прокси")
        await asyncio.sleep(CHECK_EVERY)


# ------------------------------------------------------------------ HTTP
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Authorization, X-Api-Key, Content-Type",
        "Access-Control-Allow-Methods": "GET, OPTIONS", "Cache-Control": "no-store"}


@web.middleware
async def mw(request: web.Request, handler):
    if request.method == "OPTIONS":
        return web.Response(status=204, headers=CORS)
    if request.path.startswith("/api/"):
        given = request.headers.get("X-Api-Key") or ""
        a = request.headers.get("Authorization", "")
        if a.lower().startswith("bearer "):
            given = a[7:].strip()
        if not given or not hmac.compare_digest(given, await api_key()):
            return web.json_response({"ok": False, "error": "UNAUTHORIZED"}, status=401, headers=CORS)
    resp = await handler(request)
    resp.headers.update(CORS)
    return resp


async def h_health(_):
    return web.json_response({"ok": True, "service": "vpn-master", "time": _iso(time.time())})


async def h_proxies(request: web.Request):
    items = await proxy_items()
    if request.query.get("online") == "1":
        items = [x for x in items if x["online"] is not False]
    if request.query.get("country"):
        items = [x for x in items if (x["country"] or "") == request.query["country"].upper()]
    return web.json_response({"ok": True, "updated_at": _iso(time.time()), "check_interval_sec": CHECK_EVERY,
                              "count": len(items), "proxies": items})


async def h_proxy(request: web.Request):
    pid = int(request.match_info["id"])
    item = next((x for x in await proxy_items() if x["id"] == pid), None)
    if not item:
        return web.json_response({"ok": False, "error": "NOT_FOUND"}, status=404)
    return web.json_response({"ok": True, "proxy": item})


async def h_pac(_):
    return web.Response(text=pac(await proxy_items()), content_type="application/x-ns-proxy-autoconfig")


def app() -> web.Application:
    a = web.Application(middlewares=[mw])
    a.router.add_get("/health", h_health)
    a.router.add_get("/api/v1/proxies", h_proxies)
    a.router.add_get("/api/v1/proxies/{id:\\d+}", h_proxy)
    a.router.add_get("/api/v1/proxy.pac", h_pac)
    return a


async def start() -> None:
    runner = web.AppRunner(app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    await api_key()
    asyncio.create_task(checker_loop())
    log.info("веб-сервер API расширения: :%s", PORT)

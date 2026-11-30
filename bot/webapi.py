"""Веб-сервер бота: API для браузерного расширения (Chrome MV3) со списком HTTPS-прокси.

Слушает 0.0.0.0:8088 внутри контейнера vpn-master (на хосте — 127.0.0.1:8088). Снаружи доступен через
reverse proxy бота (Caddy/Nginx) по https://<домен>/ — настраивается в «⚙️ Бот → 🌐 Веб-сервер».

Авторизация: Authorization: Bearer <ключ> (или X-Api-Key). Ключей несколько: только чтение, лимит в минуту,
отзыв; в базе хранится только sha256.
"""
import asyncio
import base64
import hashlib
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


# ------------------------------------------------------------------ ключи (только чтение, лимит, отзыв)
# Храним только sha256 ключа: сам ключ показывается один раз при создании.
# Все эндпоинты — GET: ключ ничего не может изменить, только прочитать список прокси.
DEFAULT_RPM = 60
FAIL_LIMIT = 20  # неверных ключей с одного IP за минуту → 429
_KEYS: list[dict] | None = None
_HITS: dict[str, list[float]] = {}
_FAILS: dict[str, list[float]] = {}
_DIRTY = False


def _hash(k: str) -> str:
    return hashlib.sha256(k.encode()).hexdigest()


async def keys() -> list[dict]:
    """[{id, name, hash, prefix, rpm, revoked, created, last_used, uses}]. Старый единственный ключ
    (webapi_key) переносится сюда как есть — значение не меняется."""
    global _KEYS
    if _KEYS is None:
        raw = await db.setting("webapi_keys")
        _KEYS = json.loads(crypto.dec(raw)) if raw else []
        old = await db.setting("webapi_key")
        if old:
            k = crypto.dec(old)
            if not any(x["hash"] == _hash(k) for x in _KEYS):
                _KEYS.append(_new_rec("Расширение (текущий ключ)", k, DEFAULT_RPM))
            await _save()
            await db.set_setting("webapi_key", None)
    return _KEYS


def _new_rec(name: str, key: str, rpm: int) -> dict:
    return {"id": secrets.token_hex(4), "name": name[:60], "hash": _hash(key), "prefix": key[:10],
            "rpm": rpm, "revoked": False, "created": time.time(), "last_used": None, "last_ip": None, "uses": 0}


async def _save() -> None:
    global _DIRTY
    await db.set_setting("webapi_keys", crypto.enc(json.dumps(_KEYS or [])))
    _DIRTY = False


async def create_key(name: str, rpm: int = DEFAULT_RPM) -> str:
    """Новый ключ только для чтения. Возвращает сам ключ — больше его нигде не увидеть."""
    k = "vmx_" + secrets.token_urlsafe(32)
    (await keys()).append(_new_rec(name, k, rpm))
    await _save()
    return k


async def update_key(kid: str, **fields) -> dict | None:
    for x in await keys():
        if x["id"] == kid:
            x.update(fields)
            await _save()
            return x
    return None


async def delete_key(kid: str) -> None:
    global _KEYS
    _KEYS = [x for x in await keys() if x["id"] != kid]
    await _save()


def _window(store: dict, k: str, now: float) -> list[float]:
    q = [t for t in store.get(k, []) if now - t < 60]
    store[k] = q
    return q


async def authorize(given: str, ip: str) -> tuple[int, str | None]:
    """→ (HTTP-код, ошибка). 200 — можно."""
    global _DIRTY
    now = time.time()
    if len(_window(_FAILS, ip, now)) >= FAIL_LIMIT:
        return 429, "TOO_MANY_FAILED_ATTEMPTS"
    rec = next((x for x in await keys() if given and hmac.compare_digest(x["hash"], _hash(given))), None)
    if not rec or rec.get("revoked"):
        _FAILS[ip].append(now)
        return 401, "REVOKED" if rec else "UNAUTHORIZED"
    hits = _window(_HITS, rec["id"], now)
    if len(hits) >= int(rec.get("rpm") or DEFAULT_RPM):
        return 429, "RATE_LIMIT"
    hits.append(now)
    rec["uses"] = int(rec.get("uses") or 0) + 1
    rec["last_used"], rec["last_ip"] = now, ip
    _DIRTY = True
    return 200, None


async def flush_loop() -> None:
    """Счётчики использования пишем в базу раз в минуту, а не на каждый запрос."""
    while True:
        await asyncio.sleep(60)
        if _DIRTY:
            try:
                await _save()
            except Exception:  # noqa: BLE001
                log.exception("сохранение ключей")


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
        if request.method not in ("GET", "HEAD"):
            return web.json_response({"ok": False, "error": "READ_ONLY"}, status=405, headers=CORS)
        given = request.headers.get("X-Api-Key") or ""
        a = request.headers.get("Authorization", "")
        if a.lower().startswith("bearer "):
            given = a[7:].strip()
        # последний адрес добавил наш прокси — первый клиент мог подделать
        ip = (request.headers.get("X-Forwarded-For") or request.remote or "?").split(",")[-1].strip()
        code, err = await authorize(given, ip)
        if code != 200:
            hdr = {**CORS, **({"Retry-After": "60"} if code == 429 else {})}
            return web.json_response({"ok": False, "error": err}, status=code, headers=hdr)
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
    await keys()
    asyncio.create_task(checker_loop())
    asyncio.create_task(flush_loop())
    log.info("веб-сервер API расширения: :%s", PORT)

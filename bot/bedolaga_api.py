"""Web API бота Bedolaga (X-API-Key = WEB_API_DEFAULT_TOKEN): рекламные кампании для отслеживания.
Сначала по HTTPS через домен вебхуков (там весь :8080 бота), если не вышло — через SSH изнутри контейнера."""
import json
import shlex

import httpx

from . import crypto, db, proxy, ssh


class BdError(Exception):
    pass


async def _via_ssh(b: db.Bedolaga, method: str, path: str, body: dict | None):
    s = await db.get(db.Server, b.server_id) if b.server_id else None
    if not s:
        raise BdError("у бота Bedolaga не привязан сервер")
    ct = (await proxy.containers(s)).get("bot", "remnawave_bot")
    py = ("import json,sys,urllib.request as u;"
          "r=u.Request('http://127.0.0.1:8080'+sys.argv[1],data=(sys.argv[3].encode() if sys.argv[3] else None),"
          "method=sys.argv[2],headers={'X-API-Key':sys.argv[4],'Content-Type':'application/json'});"
          "\ntry:\n print(u.urlopen(r,timeout=20).read().decode())\n"
          "except u.HTTPError as e:\n print(json.dumps({'_status':e.code,'_body':e.read().decode()[:500]}))")
    cmd = (f"docker exec {shlex.quote(ct)} python -c {shlex.quote(py)} {shlex.quote(path)} {method} "
           f"{shlex.quote(json.dumps(body) if body else '')} {shlex.quote(crypto.dec(b.web_api_token_enc))}")
    code, out = await ssh.run(s, cmd, timeout=60)
    try:
        d = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise BdError(f"нет ответа от Web API Bedolaga: {out.strip()[-200:]}") from None
    if isinstance(d, dict) and "_status" in d:
        raise BdError(f"HTTP {d['_status']}: {d['_body'][:200]}")
    return d


async def call(b: db.Bedolaga, method: str, path: str, body: dict | None = None):
    if not b.web_api_token_enc:
        raise BdError("у бота Bedolaga нет токена Web API (WEB_API_DEFAULT_TOKEN)")
    if b.hooks_domain:
        try:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.request(method, f"https://{b.hooks_domain}{path}", json=body,
                                    headers={"X-API-Key": crypto.dec(b.web_api_token_enc)})
            if r.status_code < 500 and r.headers.get("content-type", "").startswith("application/json"):
                if r.status_code >= 400:
                    raise BdError(f"HTTP {r.status_code}: {r.text[:200]}")
                return r.json()
        except httpx.HTTPError:
            pass
    return await _via_ssh(b, method, path, body)


async def create_campaign(b: db.Bedolaga, name: str, param: str) -> dict:
    return await call(b, "POST", "/campaigns", {"name": name[:255], "start_parameter": param, "bonus_type": "none"})


async def campaigns(b: db.Bedolaga) -> dict[int, dict]:
    out, off = {}, 0
    while True:
        r = await call(b, "GET", f"/campaigns?limit=200&offset={off}")
        for c in r.get("items") or []:
            out[c["id"]] = c
        off += 200
        if off >= (r.get("total") or 0):
            return out


async def bot_username(b: db.Bedolaga) -> str:
    tok = crypto.dec(b.bot_token_enc) if b.bot_token_enc else ""
    if not tok:
        raise BdError("нет токена бота Bedolaga")
    async with httpx.AsyncClient(timeout=15) as c:
        r = (await c.get(f"https://api.telegram.org/bot{tok}/getMe")).json()
    if not r.get("ok"):
        raise BdError("Telegram не принял токен бота Bedolaga")
    return r["result"]["username"]

"""Защита панели — как в документации Remnawave (docs.rw/security):

Caddy  → «Caddy with custom path» (образ remnawave/caddy-with-auth, плагин caddy-security):
         вход https://панель/<путь> → логин/пароль портала (+ MFA), API — заголовок X-Api-Key: <API-ключ портала>.
         Ключ для бота/Bedolaga vpn-master выпускает сам и кладёт в users.json портала.
Nginx  → «TinyAuth for Nginx» (ghcr.io/maposia/remnawave-tinyauth:v5) на своём домене входа,
         API — X-Api-Key: Basic base64(логин:пароль) отдельного API-пользователя TinyAuth.

Всё хранится в panels.auth_enc (зашифрованный JSON), путь входа — в panels.cookie_enc.
"""
import base64
import json
import secrets
import string
from datetime import datetime, timezone

from . import crypto, db

API_MODES = {"protected": "🔒 API тоже закрыт (X-Api-Key)",
             "sub": "📄 открыт только /api/sub/*",
             "open": "🌐 весь /api/* открыт"}
CADDY_USERS = "/data/.local/caddy/users.json"
TA_API_USER = "vmapi"


def _alnum(n: int) -> str:
    a = string.ascii_letters + string.digits
    while True:
        s = "".join(secrets.choice(a) for _ in range(n))
        if any(c.islower() for c in s) and any(c.isupper() for c in s) and any(c.isdigit() for c in s):
            return s


def new_route() -> str:
    return _alnum(24)


def conf(p: db.Panel) -> dict:
    try:
        return json.loads(crypto.dec(p.auth_enc)) if p.auth_enc else {}
    except Exception:  # noqa: BLE001
        return {}


def set_conf(p: db.Panel, c: dict) -> None:
    p.auth_enc = crypto.enc(json.dumps(c))


def route(p: db.Panel) -> str | None:
    return crypto.dec(p.cookie_enc) if p.protected and p.cookie_enc else None


def xkey(p: db.Panel) -> str | None:
    """Значение заголовка X-Api-Key для API через домен панели (бот, Bedolaga, Link Extractor)."""
    return conf(p).get("xkey") if p.protected else None


def bcrypt_hash(s: str) -> str:
    import bcrypt
    return bcrypt.hashpw(s.encode(), bcrypt.gensalt(10)).decode().replace("$2b$", "$2a$", 1)


def ensure(p: db.Panel, kind: str, **over) -> dict:
    """Заполнить недостающее (логин, пароль, путь, ключи) под тип прокси kind и вернуть conf."""
    c = conf(p)
    c.update({k: v for k, v in over.items() if v is not None})
    c.setdefault("user", "admin")
    c.setdefault("pass", _alnum(20))
    c.setdefault("email", f"admin@{p.domain}")
    c.setdefault("mfa", True)
    c.setdefault("api", "protected")
    if not p.cookie_enc:
        p.cookie_enc = crypto.enc(new_route())
    c.setdefault("ckey", _alnum(72))  # API-ключ caddy-security: 64–72 символа [A-Za-z0-9]
    c.setdefault("ta_pass", _alnum(32))
    c["kind"] = kind
    if kind == "nginx":
        c["xkey"] = "Basic " + base64.b64encode(f"{TA_API_USER}:{c['ta_pass']}".encode()).decode()
    else:
        c["xkey"] = c["ckey"]
    p.protected = True
    set_conf(p, c)
    return c


def login_url(p: db.Panel) -> str:
    """Куда идти браузером."""
    if not p.protected:
        return f"https://{p.domain}"
    c = conf(p)
    if c.get("kind") == "nginx":
        return f"https://{p.domain}"  # TinyAuth сам перекинет на домен входа
    return f"https://{p.domain}/{route(p)}"


def caddy_key_json(c: dict) -> dict:
    """Запись API-ключа для users.json caddy-security (как создаёт портал: prefix = первые 24 символа)."""
    k = c["ckey"]
    return {"id": _alnum(40), "prefix": k[:24], "usage": "api", "comment": "VPNMASTER",
            "payload": bcrypt_hash(k), "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def tinyauth_users(c: dict) -> str:
    """Файл пользователей TinyAuth: логин:bcrypt (админ + API-пользователь бота)."""
    return f"{c['user']}:{bcrypt_hash(c['pass'])}\n{TA_API_USER}:{bcrypt_hash(c['ta_pass'])}\n"

"""🧦 HTTPS-прокси для браузерного расширения (gost: TLS + логин/пароль) и 🌐 веб-сервер бота с API для расширения."""
import asyncio
import json
import secrets
import string
import time
from datetime import datetime

import httpx
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from .. import crypto, db, proxy, scripts, ssh, webapi
from ..forms import Field, form, start_form
from ..runner import run_task
from ..ui import Card, chat_id, h, kb, say, show
from .servers import SERVER_FIELDS, ensure_server

router = Router(name="pxs")
_CERTS: dict[int, list] = {}


def _rand(n: int) -> str:
    a = string.ascii_letters + string.digits
    return "".join(secrets.choice(a) for _ in range(n))


def _st(p: db.ProxyServer) -> str:
    if not p.enabled:
        return "⏸"
    st = webapi.STATUS.get(p.id)
    if not st:
        return "⚪️"
    return "🟢" if st.get("online") else "🔴"


# ------------------------------------------------------------------ установка
async def cert_choices(values, ctx):
    rows = [("🆕 Выпустить новый (certbot, как для self-steal)", "new")]
    sid = values.get("server")
    if isinstance(sid, int):
        if sid not in _CERTS:
            _CERTS[sid] = []
            try:
                s = await db.get(db.Server, sid)
                code, out = await asyncio.wait_for(ssh.run(s, scripts.CERT_LIST, timeout=40), 45)
                for line in out.splitlines():
                    if line.startswith("##VM CERT="):
                        root, name, doms, end = (line[10:].split("|") + ["", "", "", ""])[:4]
                        _CERTS[sid].append((root, name, doms.strip(), end.strip()))
            except Exception:  # noqa: BLE001
                pass
        for root, name, doms, end in _CERTS[sid]:
            rows.append((f"📜 {name} · {doms[:40]}" + (f" · до {end[:11]}" if end else ""), f"{root}|{name}"))
    return rows


@router.callback_query(F.data == "inst:px")
async def inst_px(c: CallbackQuery, state: FSMContext):
    _CERTS.clear()
    await start_form(c, state, "inst_px")


@form("inst_px", "🧦 HTTPS-прокси для расширения", SERVER_FIELDS + [
    Field("name", "Название (его увидит расширение), например <code>Germany-1</code>:"),
    Field("country", "Код страны (2 буквы, например <code>DE</code>) — или пропусти:", optional=True, default=""),
    Field("domain", "Домен прокси (A-запись на этот сервер), например <code>de-px.example.com</code>.\n"
                    "Расширение подключается к нему по TLS — сертификат должен быть на этот домен:", "domain"),
    Field("port", "TCP-порт прокси (должен быть свободен), например <code>4443</code>:", "port",
          optional=True, default=4443),
    Field("cert", "Сертификат для TLS: выпустить новый в <code>/opt/certbot/certs</code> (как self-steal нод) "
                  "или взять уже существующий с сервера:", "choice", choices=cert_choices),
    Field("email", "E-mail для Let's Encrypt (или пропусти):", optional=True, default="",
          when=lambda v: v.get("cert") == "new"),
])
async def inst_px_done(event, values, ctx):
    try:
        server = await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("🏠 Меню", "menu")]))
    if any(x.server_id == server.id and x.port == values["port"] for x in await db.all_(db.ProxyServer)):
        return await say(event, f"❌ На {h(server.name)} уже есть наш прокси на порту {values['port']}.",
                         kb([("🔁 Заново", "inst:px")]))
    cert = values["cert"]
    if cert == "new":
        mode, root, name = "new", f"{scripts.CERTBOT_DIR}/certs", None
    else:
        mode, (root, name) = "existing", cert.split("|", 1)
    p = await db.save(db.ProxyServer(
        name=values["name"][:100], slug="tmp", server_id=server.id, country=(values.get("country") or "").upper()[:2] or None,
        domain=values["domain"], port=values["port"], cert_root=root, cert_name=name or "tmp",
        username="vm" + _rand(10), password_enc=crypto.enc(_rand(28)), enabled=True))
    p.slug = f"px{p.id}"
    if mode == "new":
        p.cert_name = f"proxy-{p.slug}"
    p = await db.save(p)
    res = await run_task(event.bot, chat_id(event), server, f"HTTPS-прокси {p.name} ({p.domain}:{p.port})",
                         scripts.px_install(slug=p.slug, port=p.port, domain=p.domain, cert_mode=mode,
                                            cert_root=p.cert_root, cert_name=p.cert_name, email=values.get("email") or None,
                                            username=p.username, password=crypto.dec(p.password_enc)))
    if not res.ok:
        await db.delete(p)
        return await say(event, "❌ Прокси не установился — лог выше. В базу не добавлял.",
                         kb([("🔁 Заново", "inst:px"), ("🏠 Меню", "menu")]))
    st = await webapi.check_proxy(p)
    ext = ("✅ снаружи работает" if st["online"] else
           f"⚠️ снаружи пока не отвечает: <code>{h(st.get('error') or '')}</code> — проверь DNS домена и firewall хостера")
    web = await db.setting("web_domain")
    await say(event, f"✅ <b>Прокси {h(p.name)}</b> — <code>https://{h(p.domain)}:{p.port}</code>\n{ext}\n\n"
                     "Он уже в API для расширения" + (f": <code>https://{h(web)}/api/v1/proxies</code>" if web else
                                                     " — настрой веб-сервер: ⚙️ Бот → 🌐 Веб-сервер."),
              kb([("🧦 К прокси", f"px:v:{p.id}")], [("🌐 Веб-сервер", "bw"), ("🏠 Меню", "menu")]))


# ------------------------------------------------------------------ управление
@router.callback_query(F.data == "px:list")
async def px_list(c: CallbackQuery):
    items = await db.all_(db.ProxyServer)
    srv = {s.id: s for s in await db.all_(db.Server)}
    rows = [[(f"{_st(p)} {p.name} · {p.domain}:{p.port}" + ("" if p.server_id in srv else " · ⚠️ без сервера"),
              f"px:v:{p.id}")] for p in items]
    rows.append([("📦 Установить", "inst:px", "success"), ("🔌 Проверить все", "px:chk")])
    rows.append([("🌐 API для расширения", "bw")])
    rows.append([("⬅️ Управление", "mng")])
    await show(c, f"🧦 <b>Прокси-серверы</b> ({len(items)})\n"
                  "HTTPS-прокси (TLS + логин/пароль) для браузерного расширения.\n"
                  "🟢 работает · 🔴 не отвечает · ⚪️ ещё не проверяли · ⏸ выключен (в API не отдаётся)", kb(*rows))


@router.callback_query(F.data == "px:chk")
async def px_check_all(c: CallbackQuery):
    await c.answer("Проверяю…")
    await asyncio.gather(*(webapi.check_proxy(p) for p in await db.all_(db.ProxyServer) if p.enabled))
    await px_list(c)


async def _px_screen(event, p: db.ProxyServer, note: str | None = None):
    s = await db.get(db.Server, p.server_id) if p.server_id else None
    st = webapi.STATUS.get(p.id, {})
    status = ("⏸ выключен" if not p.enabled else
              ("🟢 работает" + (f", {st['latency_ms']} мс" if st.get("latency_ms") else "")) if st.get("online") else
              (f"🔴 не отвечает ({st.get('error') or '?'})" if st else "⚪️ не проверяли"))
    card = Card(f"🧦 {p.name}", [
        ("Адрес", f"https://{p.domain}:{p.port}", "code"),
        ("Сервер", f"{s.name} · {s.host}" if s else "—"),
        ("Страна", p.country or "—"),
        ("Логин", p.username, "code"),
        ("Пароль", crypto.dec(p.password_enc), "spoiler"),
        ("Сертификат", f"{p.cert_root}/live/{p.cert_name}", "code"),
        ("Статус", status),
    ], note=note)
    i = p.id
    await show(event, "", kb(
        [("🔌 Проверить", f"px:t:{i}"), ("📋 Для расширения", f"px:js:{i}")],
        [("🔑 Новый пароль", f"px:pw:{i}"), ("✏️ Название/страна", f"px:ed:{i}")],
        [("⏸ Выключить", f"px:off:{i}")] if p.enabled else [("▶️ Включить", f"px:on:{i}", "success")],
        [("🔄 Перезапуск", f"px:rs:{i}"), ("📜 Логи", f"px:lg:{i}"), ("⬆️ Обновить", f"px:up:{i}")],
        [("🗑 Удалить", f"px:del:{i}", "danger")],
        [("⬅️ Прокси", "px:list")]), card=card)


async def _px(data: str) -> db.ProxyServer:
    return await db.get(db.ProxyServer, int(data.split(":")[2]))


@router.callback_query(F.data.startswith("px:v:"))
async def px_view(c: CallbackQuery):
    p = await _px(c.data)
    if not p:
        return await c.answer("Не найден", show_alert=True)
    await _px_screen(c, p)


@router.callback_query(F.data.startswith("px:t:"))
async def px_test(c: CallbackQuery, bot: Bot):
    p = await _px(c.data)
    await c.answer("Проверяю…")
    st = await webapi.check_proxy(p)
    s = await db.get(db.Server, p.server_id) if p.server_id else None
    if s:
        await run_task(bot, c.message.chat.id, s, f"Прокси {p.name}: проверка на сервере",
                       scripts.px_cmd(p.slug, "test", p.port, p.username, crypto.dec(p.password_enc), p.domain))
    await _px_screen(c, p, note="Снаружи: " + (f"✅ CONNECT прошёл, {st['latency_ms']} мс" if st["online"]
                                               else f"❌ {st.get('error')}"))


@router.callback_query(F.data.startswith("px:js:"))
async def px_json(c: CallbackQuery):
    p = await _px(c.data)
    item = next((x for x in await webapi.proxy_items(True) if x["id"] == p.id), {})
    await say(c, "📋 Так этот прокси отдаётся расширению (элемент <code>proxies[]</code>):\n"
                 f"<pre>{h(json.dumps(item, ensure_ascii=False, indent=1))}</pre>", kb([("⬅️ К прокси", f"px:v:{p.id}")]))


@router.callback_query(F.data.startswith("px:pw:"))
async def px_newpw(c: CallbackQuery, bot: Bot):
    p = await _px(c.data)
    s = await db.get(db.Server, p.server_id)
    pw = _rand(28)
    await c.answer()
    r = await run_task(bot, c.message.chat.id, s, f"Прокси {p.name}: новый пароль", scripts.px_set_user(p.slug, p.username, pw))
    if r.ok:
        p.password_enc = crypto.enc(pw)
        p = await db.save(p)
    await _px_screen(c, p, note="🔑 Пароль сменён — расширение получит новый из API (старый перестанет работать через ~30 с)."
                     if r.ok else "❌ Пароль не сменился — лог выше")


@router.callback_query(F.data.startswith(("px:on:", "px:off:", "px:rs:", "px:lg:", "px:up:")))
async def px_action(c: CallbackQuery, bot: Bot):
    act = c.data.split(":")[1]
    p = await _px(c.data)
    s = await db.get(db.Server, p.server_id)
    cmd = {"on": "start", "off": "stop", "rs": "restart", "lg": "logs", "up": "update"}[act]
    await c.answer()
    r = await run_task(bot, c.message.chat.id, s, f"Прокси {p.name}: {cmd}", scripts.px_cmd(p.slug, cmd))
    if act in ("on", "off") and r.ok:
        p.enabled = act == "on"
        p = await db.save(p)
        webapi.STATUS.pop(p.id, None)
    if act in ("lg",):
        return
    await _px_screen(c, p)


@router.callback_query(F.data.startswith("px:ed:"))
async def px_edit(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "px_ed", ctx={"id": int(c.data.split(":")[2])})


@form("px_ed", "✏️ Прокси", [
    Field("name", "Название (видно в расширении):"),
    Field("country", "Код страны (2 буквы) или пропусти:", optional=True, default=""),
])
async def px_ed_done(event, values, ctx):
    p = await db.get(db.ProxyServer, ctx["id"])
    p.name, p.country = values["name"][:100], (values.get("country") or "").upper()[:2] or None
    p = await db.save(p)
    await _px_screen(event, p, note="✅ Сохранено")


@router.callback_query(F.data.startswith("px:del:"))
async def px_del(c: CallbackQuery):
    p = await _px(c.data)
    await show(c, f"🗑 Удалить прокси <b>{h(p.name)}</b>? Контейнер и настройки на сервере удалю, порт в UFW закрою, "
                  "сертификат оставлю. Расширение перестанет его получать.",
               kb([("🗑 Удалить", f"px:del!:{p.id}", "danger"), ("✖️ Нет", f"px:v:{p.id}")]))


@router.callback_query(F.data.startswith("px:del!:"))
async def px_del_go(c: CallbackQuery, bot: Bot):
    p = await _px(c.data)
    s = await db.get(db.Server, p.server_id) if p.server_id else None
    await c.answer()
    if s:
        await run_task(bot, c.message.chat.id, s, f"Удаление прокси {p.name}", scripts.px_cmd(p.slug, "remove", p.port))
    await db.delete(p)
    webapi.STATUS.pop(p.id, None)
    await px_list(c)


# ------------------------------------------------------------------ 🌐 веб-сервер бота
async def _web_base() -> str | None:
    d = await db.setting("web_domain")
    return f"https://{d}" if d else None


def _ago(ts) -> str:
    if not ts:
        return "ни разу"
    d = int(time.time() - ts)
    return "только что" if d < 60 else f"{d // 60} мин назад" if d < 3600 else f"{d // 3600} ч назад" if d < 86400 \
        else f"{d // 86400} дн назад"


def ext_doc(base: str) -> str:
    return (f"<b>Базовый адрес:</b> <code>{h(base)}</code>\n"
            "<b>Заголовок:</b> <code>Authorization: Bearer &lt;ключ&gt;</code> (или <code>X-Api-Key</code>)\n\n"
            f"<code>GET {h(base)}/api/v1/proxies</code> — список (<code>?online=1</code>, <code>?country=DE</code>)\n"
            f"<code>GET {h(base)}/api/v1/proxies/&lt;id&gt;</code> — один прокси\n"
            f"<code>GET {h(base)}/api/v1/proxy.pac</code> — PAC со всеми живыми прокси\n"
            f"<code>GET {h(base)}/health</code> — без ключа\n\n"
            "Ключи — только чтение, у каждого лимит запросов в минуту (429 + Retry-After), отзыв — 401 REVOKED.")


@router.callback_query(F.data == "bw")
async def bw_menu(c: CallbackQuery):
    base = await _web_base()
    sid = int(await db.setting("web_srv") or 0)
    s = await db.get(db.Server, sid) if sid else None
    mode = await db.setting("web_mode") or ""
    ks = await webapi.keys()
    active = sum(1 for k in ks if not k.get("revoked"))
    if base:
        text = (f"🌐 <b>Веб-сервер бота</b> · API для расширения\n"
                f"Сервер бота: {h(s.name) if s else '—'} · прокси: {h(mode or '—')}\n"
                f"Ключей: {active} активных из {len(ks)}\n\n" + ext_doc(base))
    else:
        text = ("🌐 <b>Веб-сервер бота</b> · API для расширения\n\n"
                "Бот уже слушает порт 8088 у себя (на сервере — только <code>127.0.0.1:8088</code>). "
                "Чтобы расширение достучалось, нужен домен с HTTPS: «⚙️ Настроить» — укажи сервер, где стоит бот, "
                "и домен (A-запись на него). Если там уже есть Caddy/Nginx от бота — добавлю сайт в него; "
                "если 80/443 свободны — поставлю Caddy; если там чужой прокси — ничего не трогаю и дам готовый кусок конфига.")
    await show(c, text, kb([("⚙️ Настроить", "bw:set", "success" if not base else None), ("🔌 Проверить", "bw:chk")],
                           [("🔑 Ключи API", "bw:keys"), ("🧦 Прокси-серверы", "px:list")],
                           [("⬅️ Бот", "bot")]))


# ---- ключи API
@router.callback_query(F.data == "bw:keys")
async def bw_keys(c: CallbackQuery):
    ks = await webapi.keys()
    rows = [(("🚫 " if k.get("revoked") else "🔑 ") + k["name"],
             f"{k['prefix']}… · {k.get('rpm')}/мин · {k.get('uses', 0)} запр. · {_ago(k.get('last_used'))}") for k in ks]
    btns = [[(("🚫 " if k.get("revoked") else "🔑 ") + k["name"][:30], f"bw:k:{k['id']}")] for k in ks]
    btns.append([("➕ Новый ключ", "bw:kn", "success")])
    btns.append([("⬅️ Веб-сервер", "bw")])
    await show(c, "", kb(*btns), card=Card("🔑 Ключи API расширения", rows or [("Ключей", "нет")],
                                           note="Только чтение: ключ может лишь получить список прокси. "
                                                "В базе хранится хеш — сам ключ виден один раз при создании."))


async def _key(kid: str) -> dict | None:
    return next((k for k in await webapi.keys() if k["id"] == kid), None)


@router.callback_query(F.data.startswith("bw:k:"))
async def bw_key(c: CallbackQuery):
    k = await _key(c.data.split(":")[2])
    if not k:
        return await c.answer("Ключа нет", show_alert=True)
    i = k["id"]
    card = Card(f"🔑 {k['name']}", [
        ("Начало ключа", k["prefix"] + "…", "code"), ("Права", "только чтение"),
        ("Лимит", f"{k.get('rpm')} запросов в минуту"),
        ("Статус", "🚫 отозван" if k.get("revoked") else "✅ активен"),
        ("Запросов", str(k.get("uses", 0))), ("Последний", _ago(k.get("last_used"))),
        ("С адреса", k.get("last_ip") or "—"),
        ("Создан", datetime.fromtimestamp(k["created"]).strftime("%d.%m.%Y") if k.get("created") else "—"),
    ])
    await show(c, "", kb([("✅ Вернуть", f"bw:ku:{i}", "success")] if k.get("revoked") else [("🚫 Отозвать", f"bw:kr:{i}", "danger")],
                         [("⏱ Лимит", f"bw:kl:{i}"), ("✏️ Название", f"bw:ke:{i}")],
                         [("🗑 Удалить", f"bw:kd:{i}", "danger")],
                         [("⬅️ Ключи", "bw:keys")]), card=card)


@router.callback_query(F.data.startswith(("bw:kr:", "bw:ku:")))
async def bw_key_revoke(c: CallbackQuery):
    kid = c.data.split(":")[2]
    await webapi.update_key(kid, revoked=c.data.startswith("bw:kr:"))
    await c.answer("Отозван — с этим ключом больше не пустит" if c.data.startswith("bw:kr:") else "Ключ снова работает")
    await bw_key(c.model_copy(update={"data": f"bw:k:{kid}"}))


@router.callback_query(F.data.startswith("bw:kd:"))
async def bw_key_del(c: CallbackQuery):
    kid = c.data.split(":")[2]
    await show(c, "🗑 Удалить ключ насовсем? Расширения с ним перестанут получать прокси.",
               kb([("🗑 Удалить", f"bw:kd!:{kid}", "danger"), ("✖️ Нет", f"bw:k:{kid}")]))


@router.callback_query(F.data.startswith("bw:kd!:"))
async def bw_key_del_go(c: CallbackQuery):
    await webapi.delete_key(c.data.split(":")[2])
    await bw_keys(c)


@router.callback_query(F.data == "bw:kn")
async def bw_key_new(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "bw_kn")


@form("bw_kn", "➕ Ключ API (только чтение)", [
    Field("name", "Название (для себя), например <code>Chrome v1.2</code>:"),
    Field("rpm", "Лимит запросов в минуту с этим ключом (расширению обычно хватает 30–60):", "int",
          optional=True, default=webapi.DEFAULT_RPM),
])
async def bw_key_new_done(event, values, ctx):
    k = await webapi.create_key(values["name"], max(1, min(int(values.get("rpm") or 60), 6000)))
    await say(event, "✅ Ключ создан. <b>Скопируй сейчас</b> — бот хранит только его хеш и больше не покажет:\n"
                     f"<tg-spoiler><code>{h(k)}</code></tg-spoiler>", kb([("⬅️ Ключи", "bw:keys")]))


@router.callback_query(F.data.startswith(("bw:kl:", "bw:ke:")))
async def bw_key_edit(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "bw_kl" if c.data.startswith("bw:kl:") else "bw_ke", ctx={"id": c.data.split(":")[2]})


@form("bw_kl", "⏱ Лимит ключа", [Field("rpm", "Запросов в минуту:", "int")])
async def bw_kl_done(event, values, ctx):
    await webapi.update_key(ctx["id"], rpm=max(1, min(int(values["rpm"]), 6000)))
    await say(event, "✅ Лимит сохранён.", kb([("⬅️ К ключу", f"bw:k:{ctx['id']}")]))


@form("bw_ke", "✏️ Название ключа", [Field("name", "Новое название:")])
async def bw_ke_done(event, values, ctx):
    await webapi.update_key(ctx["id"], name=values["name"][:60])
    await say(event, "✅ Переименовал.", kb([("⬅️ К ключу", f"bw:k:{ctx['id']}")]))


@router.callback_query(F.data == "bw:set")
async def bw_set(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "bw_set")


@form("bw_set", "🌐 Веб-сервер бота", [
    Field("server", "🖥 <b>На каком сервере работает этот бот</b> (контейнер <code>vpn-master</code>)? "
                    "Выбери или добавь:", "choice", choices=SERVER_FIELDS[0].choices),
] + SERVER_FIELDS[1:] + [
    Field("domain", "Домен для API, например <code>api.example.com</code> (A-запись → сервер бота):", "domain"),
])
async def bw_set_done(event, values, ctx):
    try:
        s = await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("⬅️ Назад", "bw")]))
    r = await run_task(event.bot, chat_id(event), s, "Веб-сервер: смотрю сервер бота", scripts.BOTWEB_PROBE, timeout=60)
    if not r.marks.get("BOT"):
        return await say(event, f"❌ На <b>{h(s.name)}</b> не запущен контейнер <code>vpn-master</code> — "
                                "выбери сервер, где работает бот.", kb([("🔁 Ещё раз", "bw:set"), ("⬅️ Назад", "bw")]))
    pxk = r.marks.get("PROXY", "none")
    domain = values["domain"]
    if pxk == "foreign":
        await db.set_setting("web_domain", domain)
        await db.set_setting("web_srv", None)
        await db.set_setting("web_mode", "чужой прокси (вручную)")
        return await say(event, "⚠️ На 80/443 работает <b>чужой</b> прокси — не трогаю, чтобы ничего не сломать.\n"
                                "Добавь в него сайт сам:\n\n<b>Caddy</b> (на хосте):\n"
                                f"<pre>{h(domain)} {{\n  reverse_proxy 127.0.0.1:8088\n}}</pre>\n"
                                "<b>Nginx</b> (на хосте), в server {{ … }} с TLS для домена:\n"
                                "<pre>location / {\n  proxy_pass http://127.0.0.1:8088;\n  proxy_set_header Host $host;\n}</pre>\n"
                                "Если прокси в Docker — подключи бота к его сети "
                                "(<code>docker network connect &lt;сеть&gt; vpn-master</code>) и проксируй на "
                                "<code>vpn-master:8088</code>.\n\nПотом — «🔌 Проверить».",
                         kb([("🔌 Проверить", "bw:chk"), ("⬅️ Назад", "bw")]))
    old = (await db.setting("web_srv"), await db.setting("web_domain"), await db.setting("web_mode"))
    await db.set_setting("web_srv", str(s.id))
    await db.set_setting("web_domain", domain)
    kind = pxk if pxk in ("caddy", "nginx") else proxy.kind_of(s)
    await db.set_setting("web_mode", f"{kind} от бота")
    res = await proxy.apply(event.bot, chat_id(event), s, f"{kind.capitalize()}: {domain} → бот", kind=kind)
    if not res or not res.ok:
        for k, v in zip(("web_srv", "web_domain", "web_mode"), old):
            await db.set_setting(k, v)
        return await say(event, "❌ Прокси не применился — прежний оставлен (лог выше).", kb([("⬅️ Назад", "bw")]))
    await asyncio.sleep(3)
    ok, info = await _probe(f"https://{domain}")
    await say(event, ("✅" if ok else "⚠️") + f" Веб-сервер: <code>https://{h(domain)}</code> — {h(info)}\n\n"
              + ext_doc(f"https://{domain}"), kb([("🔑 Ключи API", "bw:keys"), ("⬅️ Веб-сервер", "bw")]))


async def _probe(base: str) -> tuple[bool, str]:
    """Снаружи: /health отвечает, а /api без ключа — 401 (значит, запросы доходят до бота и ключ обязателен)."""
    try:
        async with httpx.AsyncClient(timeout=15) as cl:
            r = await cl.get(base + "/health")
            r2 = await cl.get(base + "/api/v1/proxies")
        if r.status_code == 200 and r.json().get("service") == "vpn-master" and r2.status_code == 401:
            return True, "отвечает, без ключа API закрыт (401)"
        return False, f"/health → {r.status_code}, /api/v1/proxies без ключа → {r2.status_code}"
    except Exception as e:  # noqa: BLE001
        return False, f"не отвечает ({type(e).__name__}: {e})"[:200]


@router.callback_query(F.data == "bw:chk")
async def bw_check(c: CallbackQuery):
    base = await _web_base()
    if not base:
        return await c.answer("Сначала «⚙️ Настроить»", show_alert=True)
    await c.answer("Проверяю…")
    ok, info = await _probe(base)
    await say(c, ("✅ " if ok else "❌ ") + f"<code>{h(base)}</code>: {h(info)}", kb([("⬅️ Веб-сервер", "bw")]))

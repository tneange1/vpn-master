"""Раздел 1: «Установка» — Remnawave, Bedolaga Bot, Bedolaga Cabinet, подключение существующей панели."""
import dataclasses
import secrets
import string

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from .. import pauth, crypto, db, proxy, scripts
from ..forms import Field, form, start_form
from ..rw_api import RwError
from ..runner import run_task
from ..ui import chat_id, h, kb, say, show
from .panels import ensure_api_token
from .servers import SERVER_FIELDS, ensure_server, server_fields, unprefix

router = Router(name="install")


def strong_password(n: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    while True:
        p = "".join(secrets.choice(alphabet) for _ in range(n))
        if any(ch.islower() for ch in p) and any(ch.isupper() for ch in p) and any(ch.isdigit() for ch in p):
            return p


def fields_when(fields: list, cond) -> list:
    """Копия полей, которые показываются только при cond(values)."""
    out = []
    for f in fields:
        old = f.when
        out.append(dataclasses.replace(f, when=lambda v, old=old: cond(v) and (old is None or old(v))))
    return out


PROXY_CHOICES = [("Caddy — сертификаты сам (рекомендую)", "caddy"), ("Nginx + certbot", "nginx")]


PROTECT_HELP = ("Защитить панель как в docs.rw/security?\n"
                "• Caddy — <i>Caddy with custom path</i>: вход <code>https://панель/путь</code>, логин/пароль + MFA;\n"
                "• Nginx — <i>TinyAuth</i>: страница входа на своём домене.\n"
                "API (этот бот, Bedolaga) ходит с заголовком <code>X-Api-Key</code> — ключ бот выпустит сам.")
TA_FIELD_PROMPT = ("Домен страницы входа TinyAuth, например <code>auth.example.com</code> "
                   "(тот же корневой домен, что у панели; A-запись на этот сервер):")


def protect_text(p: db.Panel) -> str:
    """Строки с доступом к защищённой панели."""
    if not p.protected:
        return "Защита: выкл\n"
    c = pauth.conf(p)
    kind = c.get("kind", "caddy")
    t = (f"Защита: 🔒 {'Caddy with custom path' if kind == 'caddy' else 'TinyAuth (' + h(c.get('ta_domain') or '—') + ')'}"
         f"{' + MFA' if kind == 'caddy' and c.get('mfa', True) else ''}\n"
         f"Вход: <tg-spoiler>{h(pauth.login_url(p))}</tg-spoiler>\n"
         f"Логин портала: <code>{h(c.get('user', '—'))}</code> · пароль: <tg-spoiler><code>{h(c.get('pass', '—'))}</code></tg-spoiler>\n")
    if kind == "caddy" and c.get("mfa", True):
        t += "<i>При первом входе портал попросит привязать MFA (Google Authenticator).</i>\n"
    return t


async def _pick_proxy(event, server: db.Server, wanted: str | None) -> str:
    """На сервере может быть только один наш прокси — если он уже есть, используем его."""
    kind = server.proxy or wanted or "caddy"
    if server.proxy and wanted and wanted != server.proxy:
        await say(event, f"ℹ️ На сервере уже стоит {server.proxy.capitalize()} от бота — использую его.")
    if server.proxy != kind:
        server.proxy = kind
        await db.save(server)
    return kind


@router.callback_query(F.data == "inst")
async def install_menu(c: CallbackQuery):
    await show(c, "📦 <b>Установка</b>\n\n"
                  "Перед установкой направь A-записи доменов на нужные серверы.\n"
                  "Сервер выбираешь в первом шаге (или добавляешь новый: IP, пользователь, пароль или SSH-ключ).\n\n"
                  "Ноды ставятся из панели: Управление → Панели → панель → 🛰 Ноды → ➕.\n"
                  "Уже установленные панель или бот подключаются в «🛠 Управление».",
               kb([("🌊 Remnawave (панель + подписка)", "inst:rw")],
                  [("🤖 Bedolaga Bot (+ кабинет)", "inst:bb")],
                  [("🧦 Прокси-сервер (HTTPS для расширения)", "inst:px")],
                  [("⬅️ Назад", "menu")]))


# ------------------------------------------------------------------ Remnawave
@form("inst_rw", "🌊 Установка Remnawave", SERVER_FIELDS + [
    Field("name", "Название панели (для себя):"),
    Field("domain", "Домен панели, например <code>panel.example.com</code>:", "domain"),
    Field("sub", "Домен страницы подписки, например <code>sub.example.com</code>:", "domain"),
    Field("sub_where", "Куда поставить страницу подписки?", "choice",
          choices=[("📍 На сервер панели", "here"), ("📦 На отдельный сервер", "other")]),
] + server_fields("ss_", "🖥 <b>Сервер для страницы подписки</b>: выбери из списка или добавь новый.",
                  lambda v: v.get("sub_where") == "other") + [
    Field("le", "Поставить Link Extractor на сервер с подпиской?\n"
                "(подписка будет идти через экстрактор; управление — в карточке панели)", "choice",
          choices=[("🔗 Да", True), ("Нет", False)]),
    Field("admin", "Логин супер-админа (пароль сгенерирую сам):", optional=True, default="admin"),
    Field("proxy", "Reverse proxy:", "choice", choices=PROXY_CHOICES),
    Field("protect", PROTECT_HELP, "choice", choices=[("🔒 Да, защитить", True), ("Нет", False)]),
    Field("ta", TA_FIELD_PROMPT, "domain", when=lambda v: v.get("proxy") == "nginx" and v.get("protect")),
    Field("email", "E-mail для Let's Encrypt:", optional=True, default="", when=lambda v: v.get("proxy") == "nginx"),
])
async def inst_rw_done(event, values, ctx):
    here = values.get("sub_where", "here") == "here"
    try:
        server = await ensure_server(event, values)
        sub_srv = server if here else await ensure_server(event, unprefix(values, "ss_"))
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("🏠 Меню", "menu")]))
    if sub_srv and sub_srv.id == server.id:
        here = True
    admin_pass = strong_password()
    panel = await db.save(db.Panel(
        name=values["name"], server_id=server.id, domain=values["domain"], sub_domain=values["sub"],
        api_url=f"https://{values['domain']}", admin_user=values["admin"] or "admin",
        admin_pass_enc=crypto.enc(admin_pass), managed_proxy=True, sub_local=here))
    if not here:
        await db.set_setting(f"sub_srv:{panel.id}", str(sub_srv.id))
    res = await run_task(event.bot, chat_id(event), server, f"Установка Remnawave {panel.domain}",
                         scripts.remnawave_install(panel.domain, panel.sub_domain, panel.admin_user, admin_pass,
                                                   with_subpage=here))
    token = res.marks.get("RW_TOKEN")
    if token:
        panel.api_token_enc = crypto.enc(token)
    kind = await _pick_proxy(event, server, values.get("proxy"))
    if values.get("protect"):
        panel.protected = True
        pauth.ensure(panel, kind, ta_domain=values.get("ta"))
    panel = await db.save(panel)
    email = values.get("email") or None
    pres = await proxy.apply(event.bot, chat_id(event), server, f"{kind.capitalize()}: панель" + (" и подписка" if here else ""),
                             kind=kind, email=email)
    panel = await db.get(db.Panel, panel.id)
    extra, ok = [], bool(res.ok and pres and pres.ok)
    if not here:
        if not token:
            try:
                token = await ensure_api_token(panel)
            except RwError as e:
                extra.append(f"⚠️ API-токен не получен: <code>{h(e)}</code>")
        if token:
            r2 = await run_task(event.bot, chat_id(event), sub_srv, f"Страница подписки {panel.sub_domain}",
                                scripts.subpage_remote_install(panel.api_url, token, proxy.panel_cookie(panel)))
            ok = ok and r2.ok
            extra.append(f"📄 Страница подписки на {h(sub_srv.name)}" + ("" if r2.ok else " — ⚠️ ошибка, лог выше"))
    if values.get("le"):
        from .linkext import install_le
        le_ok, line = await install_le(event.bot, chat_id(event), panel, sub_srv)
        extra.append(line)
        ok = ok and le_ok
        panel = await db.get(db.Panel, panel.id)
        if here or panel.protected:  # маршруты экстрактора / доступ экстрактора к API панели
            await proxy.apply(event.bot, chat_id(event), server, "Прокси панели: Link Extractor", kind=kind)
    if not here:
        skind = await _pick_proxy(event, sub_srv, values.get("proxy"))
        r3 = await proxy.apply(event.bot, chat_id(event), sub_srv, f"{skind.capitalize()}: подписка {panel.sub_domain}",
                               kind=skind, email=email)
        ok = ok and bool(r3 and r3.ok)
    panel = await db.get(db.Panel, panel.id)
    text = (f"{'✅' if ok else '⚠️'} <b>Remnawave: {h(panel.name)}</b>\n"
            + protect_text(panel) +
            f"Подписка: https://{h(panel.sub_domain)}" + ("" if here else f" (сервер {h(sub_srv.name)})") + "\n"
            + "".join(x + "\n" for x in extra) +
            f"Логин: <code>{h(panel.admin_user)}</code>\n"
            f"Пароль: <tg-spoiler><code>{h(admin_pass)}</code></tg-spoiler>\n"
            f"API-токен: {'<tg-spoiler><code>' + h(token) + '</code></tg-spoiler>' if token else '❌ не получен — задай вручную'}\n"
            f"Прокси: {kind.capitalize()}\n\n"
            "Всё сохранено в БД (Управление → Панели → 🔑 Доступ к API).")
    await say(event, text, kb([("🖥 К панели", f"pn:v:{panel.id}")], [("🏠 Меню", "menu")]))


@router.callback_query(F.data == "inst:rw")
async def inst_rw(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "inst_rw")


# ------------------------------------------------------------------ Bedolaga Bot
async def panel_choices(values, ctx):
    return [(f"🖥 {p.name} ({p.domain})", p.id) for p in await db.all_(db.Panel)]


async def bot_where_choices(values, ctx):
    p = await db.get(db.Panel, values["panel"])
    srv = await db.get(db.Server, p.server_id) if p else None
    rows = [(f"🖥 На сервер с панелью ({srv.name})", "same")] if srv else []
    return rows + [("📦 На отдельный сервер", "other")]


def _other(v):
    return v.get("where") == "other"


@form("inst_bb", "🤖 Установка Bedolaga Bot", [
    Field("panel", "К какой панели Remnawave подключить бота?", "choice", choices=panel_choices),
    Field("where", "Куда ставить бота?", "choice", choices=bot_where_choices),
] + fields_when(SERVER_FIELDS, _other) + [
    Field("proxy", "Reverse proxy на сервере бота:", "choice", choices=PROXY_CHOICES, when=_other),
    Field("name", "Название бота (для себя):"),
    Field("token", "Токен бота от @BotFather (сообщение удалю):", secret=True),
    Field("admins", "Telegram ID админов через запятую:", "ids"),
    Field("hooks", "Домен для вебхуков/API бота, например <code>hooks.example.com</code>:", "domain"),
    Field("cab", "Поставить к боту Bedolaga Cabinet (веб-кабинет с входом через Telegram)?", "choice",
          choices=[("🗂 Да, рядом с ботом", True), ("Нет", False)]),
    Field("cab_domain", "Домен кабинета, например <code>cabinet.example.com</code> (A-запись на сервер бота):",
          "domain", when=lambda v: v.get("cab")),
])
async def inst_bb_done(event, values, ctx):
    panel = await db.get(db.Panel, values["panel"])
    try:
        server = (await db.get(db.Server, panel.server_id)) if values["where"] == "same" \
            else await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("🏠 Меню", "menu")]))
    if not server:
        return await say(event, "❌ Нет сервера для установки.")
    try:
        rw_token = await ensure_api_token(panel)
    except RwError as e:
        return await say(event, f"❌ Нужен API-токен панели, а выпустить его не вышло: <code>{h(e)}</code>",
                         kb([("🔑 Доступ к API", f"pn:api:{panel.id}")]))
    local = panel.server_id == server.id
    web_token = secrets.token_hex(32)
    script = scripts.bedolaga_install(
        bot_token=values["token"], admin_ids=values["admins"], hooks_domain=values["hooks"],
        rw_url="http://remnawave:3000" if local else panel.api_url, rw_key=rw_token, local=local,
        web_api_token=web_token, webhook_secret=secrets.token_hex(32), pg_pass=secrets.token_hex(16),
        rw_cookie=proxy.panel_cookie(panel))
    b = await db.save(db.Bedolaga(name=values["name"], server_id=server.id, panel_id=panel.id,
                                  bot_token_enc=crypto.enc(values["token"]), admin_ids=values["admins"],
                                  hooks_domain=values["hooks"], web_api_token_enc=crypto.enc(web_token)))
    res = await run_task(event.bot, chat_id(event), server, f"Установка Bedolaga {b.name}", script)
    if res.marks.get("BEDOLAGA_COMPOSE"):
        b.compose_file = res.marks["BEDOLAGA_COMPOSE"]
        b = await db.save(b)
    ok, cab_line = res.ok, ""
    if res.ok and values.get("cab"):
        cab_ok = await _cabinet(event, b, server, server, values["cab_domain"])
        ok = ok and cab_ok
        cab_line = f"Кабинет: https://{h(values['cab_domain'])}" + ("" if cab_ok else " — ⚠️ ошибка, лог выше") + "\n" \
                   "Укажи домен кабинета в @BotFather → Bot Settings → Domain (вход через Telegram).\n"
    kind = await _pick_proxy(event, server, values.get("proxy"))
    pres = await proxy.apply(event.bot, chat_id(event), server, f"{kind.capitalize()}: {b.hooks_domain}", kind=kind)
    ok = ok and bool(pres and pres.ok)
    await say(event, f"{'✅' if ok else '⚠️'} Bedolaga <b>{h(b.name)}</b>\n"
                     f"Вебхуки и API: https://{h(b.hooks_domain)}\n" + cab_line +
                     f"Сервер: {h(server.name)} ({'рядом с панелью, docker-compose.local' if local else 'отдельный'})\n"
                     "Web API токен сохранён (Управление → Bedolaga → 👁 Токены).",
              kb([("🤖 К боту", f"bd:v:{b.id}")], [("🏠 Меню", "menu")]))


async def _cabinet(event, b: db.Bedolaga, bot_srv: db.Server, cab_srv: db.Server, domain: str) -> bool:
    """Кабинет: настройки бота + фронтенд. Прокси применяет вызывающий."""
    same = bot_srv.id == cab_srv.id
    r1 = await run_task(event.bot, chat_id(event), bot_srv, "Кабинет: настройки бота",
                        scripts.cabinet_bot_env(compose_file=b.compose_file, cabinet_domain=domain,
                                                hooks_domain=b.hooks_domain))
    r2 = await run_task(event.bot, chat_id(event), cab_srv, "Кабинет: фронтенд", scripts.cabinet_front(local=same))
    if r2.ok:
        b.cabinet, b.cabinet_domain = True, domain
        await db.save(b)
        await db.set_setting(f"cabinet_srv:{b.id}", str(cab_srv.id))
    return r1.ok and r2.ok


@router.callback_query(F.data == "inst:bb")
async def inst_bb(c: CallbackQuery, state: FSMContext):
    if not await db.all_(db.Panel):
        return await show(c, "Сначала установи или подключи панель Remnawave.", kb([("⬅️ Назад", "inst")]))
    await start_form(c, state, "inst_bb")


# ------------------------------------------------------------------ Bedolaga Cabinet
async def bedolaga_choices(values, ctx):
    return [(f"🤖 {b.name} ({b.hooks_domain})", b.id) for b in await db.all_(db.Bedolaga)]


@form("inst_cab", "🗂 Установка Bedolaga Cabinet", [
    Field("bot", "Для какого бота Bedolaga?", "choice", choices=bedolaga_choices),
    Field("where", "Где ставить кабинет?", "choice",
          choices=[("🤖 Там же, где бот (рекомендую)", "same"), ("📦 На отдельный сервер", "other")]),
] + fields_when(SERVER_FIELDS, _other) + [
    Field("proxy", "Reverse proxy на сервере кабинета:", "choice", choices=PROXY_CHOICES, when=_other),
    Field("domain", "Домен кабинета, например <code>cabinet.example.com</code>:", "domain"),
])
async def inst_cab_done(event, values, ctx):
    b = await db.get(db.Bedolaga, values["bot"])
    bot_srv = await db.get(db.Server, b.server_id)
    if not bot_srv:
        return await say(event, "❌ У бота не привязан сервер.")
    same = values["where"] == "same"
    try:
        cab_srv = bot_srv if same else await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}")
    if not same and not b.hooks_domain:
        return await say(event, "❌ Для кабинета на отдельном сервере нужен домен API бота (hooks).")
    domain = values["domain"]
    cab_ok = await _cabinet(event, b, bot_srv, cab_srv, domain)
    kind = await _pick_proxy(event, cab_srv, values.get("proxy"))
    r3 = await proxy.apply(event.bot, chat_id(event), cab_srv, f"{kind.capitalize()}: {domain}", kind=kind)
    ok = cab_ok and bool(r3 and r3.ok)
    await say(event, f"{'✅' if ok else '⚠️'} Кабинет: https://{h(domain)} (сервер {h(cab_srv.name)})\n"
                     "Должен открыться вход через Telegram. Укажи домен в @BotFather → Bot Settings → Domain.",
              kb([("🏠 Меню", "menu")]))


@router.callback_query(F.data.startswith("inst:cab"))
async def inst_cab(c: CallbackQuery, state: FSMContext):
    if not await db.all_(db.Bedolaga):
        return await show(c, "Сначала установи Bedolaga Bot.", kb([("⬅️ Назад", "bd:list")]))
    parts = c.data.split(":")
    preset = {"bot": int(parts[2])} if len(parts) > 2 and parts[2].isdigit() else None
    await start_form(c, state, "inst_cab", preset=preset)

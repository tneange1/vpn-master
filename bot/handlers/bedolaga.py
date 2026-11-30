"""🤖 Bedolaga Bot и Cabinet на серверах: подхват уже установленных, статус, логи, перезапуск, обновление,
настройки .env, доступ к панели через защиту (X-Api-Key), кабинет."""
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from .. import crypto, db, discover, proxy, scripts
from ..forms import Field, form, start_form
from ..runner import run_task
from ..ui import Card, card_html, chat_id, h, kb, say, show
from .servers import server_label

router = Router(name="bedolaga")

ENV_KEYS = ["ADMIN_IDS", "BOT_TOKEN", "WEBHOOK_URL", "REMNAWAVE_API_URL", "REMNAWAVE_API_KEY",
            "SUPPORT_USERNAME", "TRIAL_DURATION_DAYS", "CABINET_ALLOWED_ORIGINS"]


def _id(data: str, i: int = 2) -> str:
    return data.split(":")[i]


async def _bot(c: CallbackQuery):
    b = await db.get(db.Bedolaga, _id(c.data))
    if not b:
        await c.answer("Бот не найден", show_alert=True)
        return None, None
    s = await db.get(db.Server, b.server_id)
    if not s:
        await c.answer("У бота не привязан сервер", show_alert=True)
    return b, s


# ------------------------------------------------------------------ список / подхват
@router.callback_query(F.data == "bd:list")
async def bd_list(c: CallbackQuery):
    srv = {x.id: x for x in await db.all_(db.Server)}
    rows = [[(f"🤖 {b.name} · " + (srv[b.server_id].name if b.server_id in srv else "⚠️ без сервера"), f"bd:v:{b.id}")]
            for b in await db.all_(db.Bedolaga)]
    rows.append([("🔗 Подключить существующего", "bd:conn"), ("📦 Установить", "inst:bb")])
    rows.append([("⬅️ Управление", "mng")])
    await show(c, "🤖 <b>Bedolaga Bot и Cabinet</b>\n\n«🔗 Подключить существующего» — укажи сервер, где бот уже стоит: "
                  "найду контейнеры, папку, compose и .env (токены, домены, панель, кабинет) и добавлю сюда.", kb(*rows))


@router.callback_query(F.data == "bd:find")
async def bd_find(c: CallbackQuery):
    rows = [[(await server_label(s), f"srv:find:{s.id}")] for s in await db.all_(db.Server)] or [[("Серверов нет", "noop")]]
    rows.append([("⬅️ Назад", "bd:list")])
    await show(c, "🔍 На каком сервере искать Bedolaga?", kb(*rows))


@router.callback_query(F.data.startswith("srv:find:"))
async def srv_find(c: CallbackQuery, bot: Bot):
    s = await db.get(db.Server, _id(c.data))
    await c.answer("Смотрю сервер…")
    info = await discover.run_discover(bot, c.message.chat.id, s)
    if info is None:
        return await say(c, "❌ Не смог осмотреть сервер.")
    notes = await discover.adopt(s, info)
    bots = [b for b in await db.all_(db.Bedolaga) if b.server_id == s.id]
    rows = [[(f"🤖 {b.name}", f"bd:v:{b.id}")] for b in bots]
    rows.append([("🩹 Фикс reverse proxy", f"srv:fix:{s.id}"), ("🖥 Сервер", f"srv:v:{s.id}")])
    await say(c, "🔍 <b>Найдено</b>\n" + ("\n".join(notes) or "ничего знакомого"), kb(*rows))


@router.callback_query(F.data.startswith("srv:bd:"))
async def srv_bots(c: CallbackQuery):
    s = await db.get(db.Server, _id(c.data))
    bots = [b for b in await db.all_(db.Bedolaga) if b.server_id == s.id]
    cabs, bot_ids = [], {b.id for b in bots}
    for b in await db.all_(db.Bedolaga):
        if b.cabinet and str(await db.setting(f"cabinet_srv:{b.id}") or b.server_id) == str(s.id) and b.id not in bot_ids:
            cabs.append(b)
    rows = [[(f"🤖 {b.name}", f"bd:v:{b.id}")] for b in bots] + [[(f"🗂 Кабинет {b.cabinet_domain}", f"bd:cab:{b.id}")] for b in cabs]
    rows.append([("🔍 Найти на сервере", f"srv:find:{s.id}"), ("📦 Установить бота", "inst:bb")])
    rows.append([("⬅️ К серверу", f"srv:v:{s.id}")])
    await show(c, f"🤖 <b>Bedolaga на {h(s.name)}</b>" + ("" if bots or cabs else "\nПока не найден."), kb(*rows))


@router.callback_query(F.data.startswith("srv:fix:"))
async def srv_fix(c: CallbackQuery, bot: Bot):
    s = await db.get(db.Server, _id(c.data))
    await c.answer("Чиню прокси…")
    await discover.fix_proxy(bot, c.message.chat.id, s)


# ------------------------------------------------------------------ карточка бота
@router.callback_query(F.data.startswith("bd:v:"))
async def bd_view(c: CallbackQuery):
    b = await db.get(db.Bedolaga, _id(c.data))
    if not b:
        return await c.answer("Бот не найден", show_alert=True)
    s = await db.get(db.Server, b.server_id)
    p = await db.get(db.Panel, b.panel_id) if b.panel_id else None
    i = b.id
    card = Card(f"🤖 {b.name}", [
        ("Сервер", f"{s.name} · {s.host}" if s else "—"),
        ("Папка", f"{b.install_dir} · {b.compose_file}", "code"),
        ("Вебхуки / API", f"https://{b.hooks_domain}" if b.hooks_domain else "—"),
        ("Панель", (p.domain + (" · 🔒 защита, X-Api-Key" if p.protected else "")) if p else "—"),
        ("Кабинет", f"https://{b.cabinet_domain}" if b.cabinet else "—"),
        ("Админы", b.admin_ids or "—", "code"),
    ])
    text = card_html(card)
    rows = [[("📊 Статус", f"bd:st:{i}"), ("📜 Логи", f"bd:lg:{i}")],
            [("🖥 Привязать к серверу", f"bd:srv:{i}", "danger")] if not s else [("🖥 Сервер бота", f"bd:srv:{i}")],
            [("🔄 Перезапуск", f"bd:rs:{i}"), ("⬆️ Обновления", f"upd:b:{i}")],
            [("⚙️ Настройки (.env)", f"bd:env:{i}"), ("🔑 Доступ к панели", f"bd:acc:{i}")],
            [("🗂 Кабинет", f"bd:cab:{i}")] if b.cabinet else [("➕ Поставить кабинет", f"inst:cab:{i}")],
            [("🩹 Фикс reverse proxy", f"srv:fix:{b.server_id}"), ("🔗 Панель", f"bd:pn:{i}")],
            [("👁 Токены", f"acc:b:{i}"), ("🗑 Убрать из бота", f"bd:del:{i}")],
            [("⬅️ Боты", "bd:list")]]
    await show(c, text, kb(*rows), card=card)


@router.callback_query(F.data.startswith(("bd:st:", "bd:lg:", "bd:rs:")))
async def bd_action(c: CallbackQuery, bot: Bot):
    b, s = await _bot(c)
    if not s:
        return
    kind = c.data.split(":")[1]
    await c.answer()
    script = scripts.BEDOLAGA_STATUS if kind == "st" else \
        scripts.bedolaga_cmd(b.install_dir, b.compose_file, "logs" if kind == "lg" else "restart")
    await run_task(bot, c.message.chat.id, s, {"st": "Статус", "lg": "Логи", "rs": "Перезапуск"}[kind] + f" · {b.name}", script)


@router.callback_query(F.data.startswith("bd:acc:"))
async def bd_access(c: CallbackQuery, bot: Bot):
    b, s = await _bot(c)
    if not s:
        return
    p = await db.get(db.Panel, b.panel_id) if b.panel_id else None
    if not p:
        return await c.answer("Сначала выбери панель (🔗 Панель)", show_alert=True)
    await c.answer()
    await proxy.sync_bedolaga_token(bot, c.message.chat.id, p)
    await say(c, "✅ Bedolaga получил доступ: " + ("REMNAWAVE_AUTH_TYPE=caddy, REMNAWAVE_CADDY_TOKEN = API-ключ "
                                                  "защиты (уходит в X-Api-Key)." if p.protected else
                                                  "защиты нет — AUTH_TYPE=api_key."),
              kb([("⬅️ К боту", f"bd:v:{b.id}")]))


@router.callback_query(F.data.startswith("bd:pn:"))
async def bd_panel_pick(c: CallbackQuery):
    i = _id(c.data)
    rows = [[(f"🖥 {p.name} · {p.domain}", f"bd:pns:{i}:{p.id}")] for p in await db.all_(db.Panel)] or [[("Панелей нет", "noop")]]
    rows.append([("⬅️ К боту", f"bd:v:{i}")])
    await show(c, "К какой панели относится бот?", kb(*rows))


@router.callback_query(F.data.startswith("bd:pns:"))
async def bd_panel_set(c: CallbackQuery):
    _, _, i, pid = c.data.split(":")
    b = await db.get(db.Bedolaga, i)
    b.panel_id = int(pid)
    await db.save(b)
    await c.answer("Сохранено")
    await bd_view(c)


@router.callback_query(F.data.startswith("bd:del:"))
async def bd_del(c: CallbackQuery):
    i = _id(c.data)
    await show(c, "🗑 Убрать бота из vpn-master? На сервере ничего не изменится.",
               kb([("🗑 Да", f"bd:delok:{i}"), ("✖️ Нет", f"bd:v:{i}")]))


@router.callback_query(F.data.startswith("bd:delok:"))
async def bd_del_ok(c: CallbackQuery):
    b = await db.get(db.Bedolaga, _id(c.data))
    if b:
        await db.delete(b)
    await bd_list(c)


# ------------------------------------------------------------------ настройки .env
@router.callback_query(F.data.startswith("bd:env:"))
async def bd_env(c: CallbackQuery, bot: Bot):
    b, s = await _bot(c)
    if not s:
        return
    await c.answer()
    await run_task(bot, c.message.chat.id, s, f".env · {b.name} (секреты скрыты)",
                   scripts.bedolaga_cmd(b.install_dir, b.compose_file, "env"))
    rows = [[(f"✏️ {k}", f"bd:ek:{b.id}:{k}")] for k in ENV_KEYS]
    rows.append([("✏️ Другая переменная", f"bd:ek:{b.id}:*")])
    rows.append([("⬅️ К боту", f"bd:v:{b.id}")])
    await say(c, "⚙️ Что поменять? После сохранения бот перезапустится.", kb(*rows))


@form("bd_env", "⚙️ Переменная Bedolaga", [
    Field("key", "Имя переменной (A-Z, 0-9, _):"),
    Field("value", "Новое значение (пусто — «-»). Сообщение удалю:", secret=True),
])
async def bd_env_done(event, values, ctx):
    import re
    key = values["key"].strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", key):
        return await say(event, "❌ Плохое имя переменной.")
    val = "" if values["value"] == "-" else values["value"]
    b = await db.get(db.Bedolaga, ctx["id"])
    s = await db.get(db.Server, b.server_id)
    res = await run_task(event.bot, chat_id(event), s, f"{b.name}: {key}",
                         scripts.bedolaga_env(b.compose_file, {key: val}, b.install_dir))
    if res.ok:
        if key == "BOT_TOKEN":
            b.bot_token_enc = crypto.enc(val)
        elif key == "ADMIN_IDS":
            b.admin_ids = val
        elif key == "WEBHOOK_URL":
            b.hooks_domain = discover._host(val) or b.hooks_domain
        await db.save(b)
    await say(event, "✅ Сохранено, бот перезапущен." if res.ok else "❌ Не вышло, лог выше.",
              kb([("⚙️ Ещё", f"bd:env:{b.id}"), ("⬅️ К боту", f"bd:v:{b.id}")]))


@router.callback_query(F.data.startswith("bd:ek:"))
async def bd_env_key(c: CallbackQuery, state: FSMContext):
    _, _, i, key = c.data.split(":")
    await start_form(c, state, "bd_env", ctx={"id": int(i)}, preset={} if key == "*" else {"key": key})


# ------------------------------------------------------------------ кабинет
async def _cab(b: db.Bedolaga):
    sid = await db.setting(f"cabinet_srv:{b.id}") or b.server_id
    s = await db.get(db.Server, sid)
    ct = (await proxy.containers(s)).get("cabinet", "cabinet_frontend") if s else "cabinet_frontend"
    return s, ct


@router.callback_query(F.data.startswith("bd:cab:"))
async def bd_cabinet(c: CallbackQuery):
    b = await db.get(db.Bedolaga, _id(c.data))
    s, ct = await _cab(b)
    i = b.id
    await show(c, f"🗂 <b>Кабинет · {h(b.name)}</b>\n"
                  f"Домен: {('https://' + h(b.cabinet_domain)) if b.cabinet_domain else '—'}\n"
                  f"Сервер: {h(s.name) if s else '—'} · контейнер <code>{h(ct)}</code>\n"
                  f"API кабинета: /api → бот Bedolaga",
               kb([("📜 Логи", f"bd:cl:{i}"), ("🔄 Перезапуск", f"bd:cr:{i}")],
                  [("⬆️ Обновить", f"bd:cu:{i}"), ("🩹 Фикс reverse proxy", f"srv:fix:{s.id}" if s else "noop")],
                  [("⬅️ К боту", f"bd:v:{i}")]))


@router.callback_query(F.data.startswith(("bd:cl:", "bd:cr:", "bd:cu:")))
async def bd_cabinet_action(c: CallbackQuery, bot: Bot):
    b = await db.get(db.Bedolaga, _id(c.data))
    s, ct = await _cab(b)
    if not s:
        return await c.answer("Нет сервера кабинета", show_alert=True)
    kind = {"cl": "logs", "cr": "restart", "cu": "update"}[c.data.split(":")[1]]
    await c.answer()
    script = scripts.cabinet_cmd(ct, kind)
    if kind != "logs":
        script += scripts.FIX_PROXY_NETS.split("\n", 1)[1]
    await run_task(bot, c.message.chat.id, s, f"Кабинет: {kind}", script)


# ------------------------------------------------------------------ сервер бота и токены
@router.callback_query(F.data.startswith("bd:srv:"))
async def bd_srv(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "bd_srv", ctx={"id": _id(c.data)})


def _srv_fields():
    from .servers import SERVER_FIELDS
    return SERVER_FIELDS


@form("bd_srv", "🖥 Сервер, где стоит Bedolaga", _srv_fields())
async def bd_srv_done(event, values, ctx):
    from .servers import ensure_server
    b = await db.get(db.Bedolaga, ctx["id"])
    try:
        s = await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("⬅️ К боту", f"bd:v:{b.id}")]))
    b.server_id = s.id
    await db.save(b)
    await say(event, f"✅ Бот <b>{h(b.name)}</b> привязан к серверу {h(s.name)}.",
              kb([("🔍 Подхватить настройки с сервера", f"srv:find:{s.id}")], [("⬅️ К боту", f"bd:v:{b.id}")]))


@router.callback_query(F.data.startswith("acc:b:"))
async def bd_tokens(c: CallbackQuery, bot: Bot):
    import asyncio
    from .servers import _delete_later
    b = await db.get(db.Bedolaga, _id(c.data))
    await c.answer()
    m = await c.message.answer(
        f"🤖 <b>{h(b.name)}</b>\nТокен бота: <tg-spoiler><code>{h(crypto.dec(b.bot_token_enc) or '—')}</code></tg-spoiler>\n"
        f"Web API: <tg-spoiler><code>{h(crypto.dec(b.web_api_token_enc) or '—')}</code></tg-spoiler>\n\n"
        "<i>Удалю через 2 минуты.</i>")
    asyncio.create_task(_delete_later(bot, m.chat.id, m.message_id, 120))


# ------------------------------------------------------------------ 🔗 подключить существующего бота
@router.callback_query(F.data == "bd:conn")
async def bd_conn(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "bd_conn")


@form("bd_conn", "🔗 Подключить Bedolaga", _srv_fields())
async def bd_conn_done(event, values, ctx):
    from .servers import ensure_server
    try:
        s = await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("⬅️ Боты", "bd:list")]))
    info = await discover.run_discover(event.bot, chat_id(event), s)
    if info is None:
        return await say(event, "❌ Не смог осмотреть сервер — лог выше.", kb([("⬅️ Боты", "bd:list")]))
    if not info.get("bot"):
        return await say(event, f"На <b>{h(s.name)}</b> не нашёл контейнер Bedolaga "
                                "(remnawave_bot / bedolaga_bot). Поставить: «📦 Установить».",
                         kb([("📦 Установить", "inst:bb"), ("⬅️ Боты", "bd:list")]))
    notes = await discover.adopt(s, info)
    bots = [b for b in await db.all_(db.Bedolaga) if b.server_id == s.id]
    rows = [[(f"🤖 {b.name}", f"bd:v:{b.id}")] for b in bots]
    rows.append([("⬅️ Боты", "bd:list")])
    await say(event, f"✅ <b>Подключено с {h(s.name)}</b>\n" + "\n".join(notes) +
                     "\n\nЕсли бот недоступен снаружи (502) — «🩹 Фикс reverse proxy» в карточке бота.", kb(*rows))

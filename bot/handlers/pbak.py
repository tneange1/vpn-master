"""🗄 Бэкапы vpn-master для панели Remnawave и 🚚 переезд панели на другой сервер (своя реализация).
С Backup-Restore (distillium, 🧩 Модификации) никак не связано.
Бэкап бота (⚙️ Бот → 💾) и бэкапы панелей — разные вещи."""
import dataclasses
import json
import socket
import time
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, Message

from .. import crypto, db, dest, panelbak, proxy
from ..cloudflare import CF, CfError
from ..forms import form, start_form
from ..panelscripts import PANEL_STOP, PANEL_UNFREEZE, node_panel_ip
from ..runner import run_task
from ..ui import Card, h, kb, say, show
from .servers import SERVER_FIELDS, ensure_server

router = Router(name="pbak")


class PanelBackupUpload(StatesGroup):
    file = State()


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} МБ" if n >= 1024 * 1024 else f"{max(1, n // 1024)} КБ"


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def _keep_txt(pol: dict) -> str:
    from ..backup import policy_text
    return policy_text(pol) + ("" if pol.get("manual") else " (ручные — вечно)")


KIND = {"manual": "✋", "auto": "⏰", "upload": "📥", "migrate": "🚚"}


# ------------------------------------------------------------------ список
@router.callback_query(F.data.startswith("pb:l:"))
async def pb_list(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await _list(c, await db.get(db.Panel, c.data.split(":")[2]))


async def _list(event, p: db.Panel, note: str | None = None):
    bks = panelbak.items(p.id)
    auto = await panelbak.auto_conf(p.id)
    rows = [(f"{KIND.get(b.get('kind'), '•')} {_when(b['mtime'])}",
             f"{_size(b['size'])} · юзеров {b.get('users', '?')}") for b in bks[:15]]
    card = Card(f"🗄 Бэкапы vpn-master · {p.name}", rows or [("Бэкапов", "пока нет")], note=(note + "\n\n" if note else "") + (
        f"Автобэкап: {'каждые ' + str(auto['hours']) + ' ч' if auto.get('hours') else 'выкл'}"
        f" · хранить: {_keep_txt(await panelbak.keep_conf(p.id))}"
        f"{', копия в Telegram' if auto.get('hours') and auto.get('tg', True) else ''}.\n"
        "Свой бэкапер бота (не Backup-Restore): архивы хранятся в vpn-master, их же использует 🚚 Переезд.\n"
        "В бэкапе всё: база панели (пользователи, подписки, сквады, хосты, ноды, профили, настройки, токены), "
        ".env с секретами, страница подписки и данные Link Extractor.\n✋ вручную · ⏰ авто · 📥 загружен · 🚚 переезд"))
    i = p.id
    btns = [[(f"{KIND.get(b.get('kind'), '•')} {_when(b['mtime'])[:16]}", f"pb:v:{i}:{b['id']}")] for b in bks[:8]]
    btns += [[("➕ Создать бэкап", f"pb:mk:{i}", "success"), ("📥 Загрузить файл", f"pb:up:{i}")],
             [("⏰ Автобэкап", f"pb:au:{i}"), ("🗂 Сколько хранить", f"keep:pb:{i}")],
             [("🚚 Переезд панели", f"pm:{i}", "primary")],
             [("⬅️ К панели", f"pn:v:{i}")]]
    await show(event, "", kb(*btns), card=card)


@router.callback_query(F.data.startswith("pb:mk:"))
async def pb_make(c: CallbackQuery, bot: Bot):
    p = await db.get(db.Panel, c.data.split(":")[2])
    await c.answer("Делаю бэкап…")
    try:
        b = await panelbak.create(p, bot=bot, chat=c.message.chat.id)
    except Exception as e:  # noqa: BLE001
        return await say(c, f"❌ Бэкап не сделан: <code>{h(e)}</code>", kb([("⬅️ Бэкапы vpn-master", f"pb:l:{p.id}")]))
    await _list(c, p, note=f"✅ Бэкап готов: {_size(b['size'])}, пользователей {b['users']}, нод {b['nodes']}")


@router.callback_query(F.data.startswith("pb:v:"))
async def pb_view(c: CallbackQuery):
    _, _, pid, bid = c.data.split(":")
    p, b = await db.get(db.Panel, pid), panelbak.get(int(pid), bid)
    if not b:
        return await c.answer("Бэкапа нет", show_alert=True)
    card = Card(f"🗄 Бэкап vpn-master {_when(b['mtime'])}", [
        ("Тип", {"manual": "вручную", "auto": "автобэкап", "upload": "загружен из файла", "migrate": "перед переездом"}
         .get(b.get("kind"), "—")),
        ("Размер", _size(b["size"])), ("Пользователей", str(b.get("users", "?"))), ("Нод", str(b.get("nodes", "?"))),
        ("Версия панели", str(b.get("image", "?"))), ("С сервера", f"{b.get('server', '?')} {b.get('host', '')}".strip()),
    ])
    i = p.id
    await show(c, "", kb([("📤 Прислать файл", f"pb:tg:{i}:{bid}")],
                         [("♻️ Восстановить на сервер панели", f"pb:rs:{i}:{bid}")],
                         [("🚚 Поднять на другом сервере (переезд)", f"pmb:{i}:{bid}")],
                         [("🗑 Удалить", f"pb:rm:{i}:{bid}", "danger")],
                         [("⬅️ Бэкапы vpn-master", f"pb:l:{i}")]), card=card)


@router.callback_query(F.data.startswith("pb:tg:"))
async def pb_send(c: CallbackQuery, bot: Bot):
    _, _, pid, bid = c.data.split(":")
    b = panelbak.get(int(pid), bid)
    if b["size"] > panelbak.TG_LIMIT:
        return await c.answer("Файл больше 49 МБ — Telegram не пропустит", show_alert=True)
    await c.answer()
    await bot.send_document(c.message.chat.id, FSInputFile(b["path"]),
                            caption="🗄 Бэкап панели (vpn-master). Внутри .env с секретами панели — не пересылай.")


@router.callback_query(F.data.startswith("pb:rm:"))
async def pb_remove(c: CallbackQuery, state: FSMContext):
    _, _, pid, bid = c.data.split(":")
    panelbak.remove(int(pid), bid)
    await c.answer("Удалён")
    await _list(c, await db.get(db.Panel, pid))


@router.callback_query(F.data.startswith("pb:rs:"))
async def pb_restore_ask(c: CallbackQuery):
    _, _, pid, bid = c.data.split(":")
    p = await db.get(db.Panel, pid)
    b = panelbak.get(int(pid), bid)
    await show(c, f"♻️ <b>Восстановить панель {h(p.name)} из бэкапа {_when(b['mtime'])}?</b>\n\n"
                  "База панели будет <b>заменена</b> данными из бэкапа — всё, что изменилось после него, пропадёт. "
                  "Текущая папка панели сохранится в /opt/vpn-master-backup. Перед восстановлением сделаю свежий "
                  "бэкап — на случай, если захочешь вернуть.",
               kb([("♻️ Восстановить", f"pb:rs!:{pid}:{bid}", "danger")], [("✖️ Отмена", f"pb:v:{pid}:{bid}")]))


@router.callback_query(F.data.startswith("pb:rs!:"))
async def pb_restore(c: CallbackQuery, bot: Bot):
    _, _, pid, bid = c.data.split(":")
    p = await db.get(db.Panel, pid)
    b = panelbak.get(int(pid), bid)
    server = await db.get(db.Server, p.server_id) if p.server_id else None
    if not (b and server):
        return await c.answer("Нет бэкапа или сервера панели", show_alert=True)
    await c.answer()
    try:
        await panelbak.create(p, bot=bot, chat=c.message.chat.id)
    except Exception as e:  # noqa: BLE001
        return await say(c, f"❌ Не сделал страховочный бэкап ({h(e)}) — восстановление отменено.",
                         kb([("⬅️ Бэкапы vpn-master", f"pb:l:{p.id}")]))
    r = await panelbak.restore(bot, c.message.chat.id, p, b, server)
    if r.ok and r.marks.get("LE_DATA") and p.link_extractor:
        from .linkext import update_le
        await update_le(bot, c.message.chat.id, p)
    users = (r.marks.get("RESTORED", "?|?").split("|") + ["?"])[0]
    await say(c, f"✅ Панель восстановлена, пользователей: {h(users)}." if r.ok else "❌ Восстановление не прошло — лог выше.",
              kb([("⬅️ Бэкапы vpn-master", f"pb:l:{p.id}"), ("🖥 К панели", f"pn:v:{p.id}")]))


# ---- загрузка файла
@router.callback_query(F.data.startswith("pb:up:"))
async def pb_upload(c: CallbackQuery, state: FSMContext):
    pid = int(c.data.split(":")[2])
    await state.set_state(PanelBackupUpload.file)
    await state.update_data(pid=pid)
    await show(c, "📥 Пришли файл бэкапа панели (<code>.tar.gz</code>, который делал этот бот), до 20 МБ — "
                  "больше Telegram боту не отдаёт.", kb([("✖️ Отмена", f"pb:l:{pid}")]))


@router.message(PanelBackupUpload.file, F.document)
async def pb_upload_file(m: Message, state: FSMContext, bot: Bot):
    pid = (await state.get_data())["pid"]
    await state.clear()
    p = await db.get(db.Panel, pid)
    if m.document.file_size and m.document.file_size > 20 * 1024 * 1024:
        return await say(m, "❌ Больше 20 МБ — Telegram не даст боту скачать. Положи архив на сервер панели "
                            "и восстанови вручную, или сделай бэкап заново из бота.", kb([("⬅️ Бэкапы vpn-master", f"pb:l:{pid}")]))
    data = (await bot.download(m.document)).read()
    try:
        b = panelbak.add_uploaded(pid, data, m.document.file_name or "")
    except RuntimeError as e:
        return await say(m, f"❌ {h(e)}", kb([("⬅️ Бэкапы vpn-master", f"pb:l:{pid}")]))
    await _list(m, p, note=f"📥 Загружен: {_size(b['size'])}, пользователей {b['users']}")


# ---- автобэкап
@router.callback_query(F.data.startswith("pb:au:"))
async def pb_auto(c: CallbackQuery):
    parts = c.data.split(":")
    pid = int(parts[2])
    if len(parts) > 3:
        if parts[3] == "tg":
            cur = await panelbak.auto_conf(pid)
            await panelbak.set_auto(pid, tg=not cur.get("tg", True))
        else:
            await panelbak.set_auto(pid, hours=int(parts[3]))
    a = await panelbak.auto_conf(pid)
    opts = [("выкл", 0), ("6 ч", 6), ("12 ч", 12), ("24 ч", 24), ("3 дня", 72)]
    await show(c, f"⏰ <b>Автобэкап панели</b>\nСейчас: {'каждые ' + str(a['hours']) + ' ч' if a.get('hours') else 'выкл'}.\n"
                  "Сколько хранить — «🗂 Сколько хранить» в списке бэкапов.",
               kb([(("✅ " if a.get("hours") == v else "") + t, f"pb:au:{pid}:{v}") for t, v in opts],
                  [(f"📤 Копия в Telegram: {'вкл' if a.get('tg', True) else 'выкл'}", f"pb:au:{pid}:tg")],
                  [("📬 Куда слать: " + dest.label(await dest.get("pbak")), f"dst:pbak:pb{pid}")],
                  [("⬅️ Бэкапы vpn-master", f"pb:l:{pid}")]))


# ------------------------------------------------------------------ 🚚 переезд панели
async def _ip(host: str) -> str:
    import asyncio
    try:
        return await asyncio.get_running_loop().run_in_executor(None, socket.gethostbyname, host)
    except OSError:
        return host


@router.callback_query(F.data.regexp(r"^(pm:\d+|pmb:\d+:[\w.-]+)$"))
async def pm_start(c: CallbackQuery, state: FSMContext):
    parts = c.data.split(":")
    pid = int(parts[1])
    p = await db.get(db.Panel, pid)
    if not p.server_id:
        return await show(c, "Сначала привяжи панель к серверу, где она сейчас стоит.",
                          kb([("🖥 Сервер панели", f"pn:srv:{pid}"), ("⬅️ К панели", f"pn:v:{pid}")]))
    await start_form(c, state, "pm_target", ctx={"pid": pid, "bid": parts[2] if parts[0] == "pmb" else None})


@form("pm_target", "🚚 Переезд панели", [dataclasses.replace(
    SERVER_FIELDS[0], prompt="🖥 <b>На какой сервер переносим панель?</b> Выбери из списка или добавь новый:")]
    + SERVER_FIELDS[1:])
async def pm_target_done(event, values, ctx):
    p = await db.get(db.Panel, ctx["pid"])
    try:
        new = await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("⬅️ К панели", f"pn:v:{p.id}")]))
    if not new:
        return await say(event, "Для переезда нужен сервер с SSH.", kb([("⬅️ К панели", f"pn:v:{p.id}")]))
    old = await db.get(db.Server, p.server_id)
    if new.id == old.id:
        return await say(event, "Это тот же сервер, где панель уже стоит. Для восстановления — «♻️ Восстановить».",
                         kb([("⬅️ Бэкапы vpn-master", f"pb:l:{p.id}")]))
    bid = ctx.get("bid")
    bots = [b for b in await db.all_(db.Bedolaga) if b.panel_id == p.id and b.server_id == old.id]
    others = [x for x in await db.all_(db.Panel) if x.server_id == old.id and x.id != p.id]
    domains = [p.domain] + ([p.sub_domain] if p.sub_local and p.sub_domain else [])
    warn = ""
    if bots:
        warn += f"\n⚠️ На старом сервере Bedolaga ({', '.join(h(b.name) for b in bots)}) — он остаётся там и будет ходить в панель по домену."
    if others:
        warn += "\n⚠️ На старом сервере есть другие панели — их не трогаю."
    src = (f"бэкап {_when(panelbak.get(p.id, bid)['mtime'])}" if bid else
           "свежий бэкап — на время переезда панель на старом сервере остановлю, чтобы ничего не потерялось")
    await say(event, f"🚚 <b>Переезд {h(p.name)}</b>: {h(old.name)} ({h(old.host)}) → <b>{h(new.name)}</b> ({h(new.host)})\n\n"
                     f"1. Источник: {src}.\n"
                     "2. На новом сервере: Docker, папка панели с теми же секретами, база из дампа — все пользователи, "
                     "подписки, сквады, хосты, ноды, настройки" + (", Link Extractor" if p.link_extractor else "") + ".\n"
                     f"3. DNS: {', '.join(h(d) for d in domains)} → {h(new.host)} (в Cloudflare могу сам).\n"
                     "4. Прокси и сертификаты на новом сервере, ноды пускают новый IP панели.\n"
                     "5. Старую панель остановлю только по кнопке в конце." + warn,
              kb([("🚚 Начать переезд", f"pm:go:{p.id}:{new.id}:{bid or '-'}", "success")],
                 [("✖️ Отмена", f"pn:v:{p.id}")]))


async def _mig(pid: int) -> dict:
    raw = await db.setting(f"pmig:{pid}")
    return json.loads(raw) if raw else {}


@router.callback_query(F.data.startswith("pm:go:"))
async def pm_go(c: CallbackQuery, bot: Bot):
    _, _, pid, sid, bid = c.data.split(":")
    p, new = await db.get(db.Panel, pid), await db.get(db.Server, sid)
    old = await db.get(db.Server, p.server_id)
    chat = c.message.chat.id
    await c.answer("Поехали 🚚")
    froze = False
    if bid == "-":
        try:
            item = await panelbak.create(p, bot=bot, chat=chat, freeze=True, kind="migrate")
            froze = True
        except Exception as e:  # noqa: BLE001
            await run_task(bot, chat, old, "Возвращаю старую панель", PANEL_UNFREEZE)
            return await say(c, f"❌ Бэкап не сделан: <code>{h(e)}</code>. Старая панель снова работает.",
                             kb([("⬅️ К панели", f"pn:v:{p.id}")]))
    else:
        item = panelbak.get(p.id, bid)
    r = await panelbak.restore(bot, chat, p, item, new)
    if not r.ok:
        if froze:
            await run_task(bot, chat, old, "Возвращаю старую панель", PANEL_UNFREEZE)
        return await say(c, "❌ На новом сервере панель не поднялась — лог выше. Старая панель снова работает.",
                         kb([("🔁 Ещё раз", f"pm:{p.id}"), ("⬅️ К панели", f"pn:v:{p.id}")]))
    users = (r.marks.get("RESTORED", "?|?").split("|") + ["?"])[0]
    await after_restore(c, bot, p, old, new, froze, f"✅ Панель поднята на {h(new.name)}, пользователей в базе: {h(users)}.",
                        br_saved=(r.marks.get("BR_CONF", ""), r.marks.get("BR_CRONL", "")))


async def after_restore(c, bot: Bot, p: db.Panel, old: db.Server, new: db.Server, froze: bool, head: str,
                        engine: str = "vm", br_saved: tuple = ("", "")):
    """Общий хвост переезда (наш бэкап или Backup-Restore): модификации на новый сервер, затем DNS."""
    chat = c.message.chat.id
    le_moved = False
    if p.link_extractor:
        from .. import le_api
        m = await le_api.mod_for(p.id)
        if m and m.server_id in (None, old.id):
            m.server_id = new.id
            await db.save(m)
            le_moved = True
    await db.set_setting(f"pmig:{p.id}", json.dumps({"old": old.id, "new": new.id, "froze": froze, "engine": engine,
                                                       "old_ip": await _ip(old.host), "le": le_moved}))
    extra = []
    if le_moved:
        from .linkext import update_le
        ok, _ = await update_le(bot, chat, p)
        extra.append("🔗 Link Extractor " + ("переехал" if ok else "не поднялся — «🔁 Пересобрать» в его карточке"))
    from .brmod import move_to as br_move
    br = await br_move(bot, chat, p, new, saved=br_saved)
    if br:
        extra.append(br)
    await _dns_screen(c, p, new, head + ("\n" + "\n".join(extra) if extra else ""))


def _domains(p: db.Panel) -> list[str]:
    from .. import pauth
    out = [p.domain]
    if p.sub_local and p.sub_domain:
        out.append(p.sub_domain)
    ta = pauth.conf(p).get("ta_domain") if p.protected else None
    if ta:
        out.append(ta)
    return out


async def _cf_zone_for(domain: str):
    """(аккаунт, zone_id, имя зоны) из Cloudflare-аккаунтов бота, если домен там есть."""
    for a in await db.all_(db.CfAccount):
        cf = CF(crypto.dec(a.token_enc), a.email)
        try:
            for z in await cf.all_zones():
                if domain == z["name"] or domain.endswith("." + z["name"]):
                    return a, z["id"], z["name"]
        except CfError:
            continue
    return None


async def _dns_screen(event, p: db.Panel, new: db.Server, head: str):
    ip = await _ip(new.host)
    doms = _domains(p)
    cf = await _cf_zone_for(p.domain)
    rows = []
    if cf:
        rows.append([(f"☁️ Переключить DNS в Cloudflare ({cf[0].name})", f"pm:dns:{p.id}", "success")])
    rows += [[("✅ DNS переключил — завершить", f"pm:fin:{p.id}", "primary")],
             [("↩️ Отменить переезд", f"pm:undo:{p.id}", "danger")]]
    await say(event, f"{head}\n\n<b>Теперь DNS</b> — A-записи на <code>{h(ip)}</code>:\n"
                     + "\n".join(f"• <code>{h(d)}</code>" for d in doms) +
                     ("\n\nЗона найдена в Cloudflare — могу переключить сам." if cf else
                      "\n\nПоменяй их у своего DNS-провайдера и нажми «✅ DNS переключил».") +
                     "\nПока DNS не переключён, пользователи ходят на старый сервер.", kb(*rows))


@router.callback_query(F.data.startswith("pm:dns:"))
async def pm_dns(c: CallbackQuery):
    p = await db.get(db.Panel, c.data.split(":")[2])
    mig = await _mig(p.id)
    new = await db.get(db.Server, mig["new"])
    ip = await _ip(new.host)
    await c.answer("Меняю DNS…")
    lines = []
    for d in _domains(p):
        z = await _cf_zone_for(d)
        if not z:
            lines.append(f"⚪️ {h(d)}: зоны нет в Cloudflare — поменяй сам")
            continue
        a, zid, _ = z
        cf = CF(crypto.dec(a.token_enc), a.email)
        try:
            recs, _ = await cf.records(zid, 1, 50, "A", d)
            recs = [r for r in recs if r["name"] == d]
            if recs:
                for r in recs:
                    await cf.patch(zid, r["id"], {"content": ip})
                lines.append(f"✅ {h(d)} → {h(ip)}" + (" (proxy сохранён)" if recs[0].get("proxied") else ""))
            else:
                await cf.create(zid, {"type": "A", "name": d, "content": ip, "ttl": 1, "proxied": False})
                lines.append(f"✅ {h(d)}: создал A → {h(ip)}")
        except CfError as e:
            lines.append(f"❌ {h(d)}: {h(e)}")
    await say(c, "☁️ <b>DNS</b>\n" + "\n".join(lines) + "\n\nTTL «Auto» — обычно расходится за 1–5 минут. "
                 "Потом жми «завершить»: бот выпустит сертификаты на новом сервере.",
              kb([("✅ Завершить переезд", f"pm:fin:{p.id}", "primary")], [("↩️ Отменить переезд", f"pm:undo:{p.id}", "danger")]))


@router.callback_query(F.data.startswith("pm:fin:"))
async def pm_finish(c: CallbackQuery, bot: Bot):
    from .panels import _test, spec_of
    p = await db.get(db.Panel, c.data.split(":")[2])
    mig = await _mig(p.id)
    if not mig:
        return await c.answer("Переезд не начат", show_alert=True)
    old, new = await db.get(db.Server, mig["old"]), await db.get(db.Server, mig["new"])
    chat = c.message.chat.id
    await c.answer()
    p.server_id = new.id
    p = await db.save(p)
    ct = await db.setting(f"ct:{old.id}")
    if ct and not await db.setting(f"ct:{new.id}"):
        await db.set_setting(f"ct:{new.id}", ct)
    kind = old.proxy or "caddy"
    res = await proxy.apply(bot, chat, new, f"{kind.capitalize()} на новом сервере", kind=kind)
    lines = ["✅ Прокси и сертификаты" if res and res.ok else
             "⚠️ Прокси не собрался (часто — DNS ещё не дошёл). Повтори «🩹 Фикс reverse proxy» в карточке панели через пару минут."]
    new_ip = await _ip(new.host)
    for n in await db.all_(db.Node, db.Node.panel_id == p.id):
        srv = await db.get(db.Server, n.server_id) if n.server_id else None
        if not srv:
            lines.append(f"⚪️ нода {h(n.name)}: сервер не привязан — открой NODE_PORT для {h(new_ip)} сам")
            continue
        spec = await spec_of(n)
        r = await run_task(bot, chat, srv, f"Нода {n.name}: доступ с нового IP панели",
                           node_panel_ip(spec.node_port, new_ip, mig.get("old_ip")), timeout=120)
        lines.append(f"{'✅' if r.ok else '❌'} нода {h(n.name)}: порт {spec.node_port} открыт для {h(new_ip)}")
    lines.append(await _test(p))
    await db.set_setting(f"pmig:{p.id}", json.dumps({**mig, "done": time.time()}))
    await say(c, f"🚚 <b>Переезд {h(p.name)} на {h(new.name)} завершён</b>\n" + "\n".join(lines) +
                 f"\n\nСтарая панель на {h(old.name)} " + ("остановлена с начала переезда" if mig.get("froze") else "ещё работает") +
                 ". Когда убедишься, что всё ок, — останови её там совсем.",
              kb([("⏹ Остановить панель на старом сервере", f"pm:stop:{p.id}", "danger")], [("🖥 К панели", f"pn:v:{p.id}")]))


@router.callback_query(F.data.startswith("pm:stop:"))
async def pm_stop_old(c: CallbackQuery, bot: Bot):
    p = await db.get(db.Panel, c.data.split(":")[2])
    mig = await _mig(p.id)
    old = await db.get(db.Server, mig.get("old")) if mig else None
    if not old:
        return await c.answer("Не знаю старый сервер", show_alert=True)
    await c.answer()
    await run_task(bot, c.message.chat.id, old, f"Остановка старой панели на {old.name}", PANEL_STOP)
    from .brmod import cleanup_old as br_cleanup
    await br_cleanup(bot, c.message.chat.id, p, old)
    await proxy.apply(bot, c.message.chat.id, old, "Прокси старого сервера без панели")
    await db.set_setting(f"pmig:{p.id}", None)
    await say(c, f"⏹ Старая панель на {h(old.name)} остановлена, папка и тома оставлены (можно удалить вручную).",
              kb([("🖥 К панели", f"pn:v:{p.id}")]))


@router.callback_query(F.data.startswith("pm:undo:"))
async def pm_undo(c: CallbackQuery, bot: Bot):
    p = await db.get(db.Panel, c.data.split(":")[2])
    mig = await _mig(p.id)
    if not mig:
        return await c.answer("Переезд не начат", show_alert=True)
    old, new = await db.get(db.Server, mig["old"]), await db.get(db.Server, mig["new"])
    await c.answer()
    await run_task(bot, c.message.chat.id, new, "Останавливаю панель на новом сервере", PANEL_STOP)
    if mig.get("froze"):
        await run_task(bot, c.message.chat.id, old, "Запускаю панель на старом сервере", PANEL_UNFREEZE)
    from .brmod import undo_move
    await undo_move(bot, c.message.chat.id, p, new)
    if mig.get("le"):
        from .. import le_api
        m = await le_api.mod_for(p.id)
        if m:
            m.server_id = old.id
            await db.save(m)
    p.server_id = old.id
    await db.save(p)
    await db.set_setting(f"pmig:{p.id}", None)
    await say(c, f"↩️ Переезд отменён: панель снова работает на {h(old.name)}. Если DNS уже переключал — верни его.",
              kb([("🖥 К панели", f"pn:v:{p.id}")]))

"""🧩 Модификации → 💾 Backup-Restore (distillium/remnawave-backup-restore), без терминала.
Бот ставит их скрипт, сам пишет config.env (токен бота, chat id, топик, папка панели, срок хранения) и cron.
Восстановление и полное меню rw-backup — во встроенном терминале (у них это интерактивно)."""
import dataclasses
import json

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from .. import brscripts, crypto, db, ssh, terminal
from ..config import OWNER_ID
from ..forms import Field, form, start_form
from ..runner import MARK_RE, run_task
from ..ui import Card, chat_id, h, kb, say, show

router = Router(name="brmod")
KIND = "backup_restore"


async def _mod(pid: int) -> db.Mod | None:
    rows = await db.all_(db.Mod, db.Mod.kind == KIND, db.Mod.panel_id == int(pid))
    return rows[0] if rows else None


def _conf(m: db.Mod | None) -> dict:
    try:
        return json.loads(crypto.dec(m.secrets_enc)) if m and m.secrets_enc else {}
    except Exception:  # noqa: BLE001
        return {}


async def _server(p: db.Panel) -> db.Server | None:
    return await db.get(db.Server, p.server_id) if p.server_id else None


async def _status(server: db.Server) -> dict:
    try:
        _, out = await ssh.run(server, brscripts.STATUS, timeout=60)
    except Exception as e:  # noqa: BLE001
        return {"ERR_SSH": str(e)}
    return dict(MARK_RE.findall(out))


def _sched_label(key: str) -> str:
    if key and key.startswith("custom:"):
        return f"своё: {key[7:]} (UTC)"
    if key and key.startswith("cron:"):
        return "cron: " + key[5:].replace(";", ", ") + " (время сервера)"
    return brscripts.SCHEDULES.get(key, ("?", ""))[0]


def installed(m: db.Mod | None) -> bool:
    return bool(m and _conf(m).get("installed"))


async def panel_mod(pid: int) -> db.Mod | None:
    """Для карточки панели — без SSH, по данным бота."""
    m = await _mod(pid)
    return m if installed(m) else None


_BY_TIMES = {"@hourly": "1h", "каждые 6 ч": "6h", "03:00 15:00": "12h", "03:00": "24h", "": "off"}


async def sync(p: db.Panel, server: db.Server, st: dict | None = None) -> db.Mod | None:
    """Подхватить backup-restore, если он уже стоит на сервере панели (настройки — из его config.env)."""
    st = st if st is not None else await _status(server)
    if st.get("ERR_SSH"):
        return await panel_mod(p.id)
    m = await _mod(p.id)
    if st.get("BR_INSTALLED") != "1":
        if m and installed(m):
            m.secrets_enc = crypto.enc(json.dumps({**_conf(m), "installed": False}))
            await db.save(m)
        return None
    m = m or db.Mod(kind=KIND, panel_id=p.id)
    conf = {**_conf(m), "installed": True}
    tok = st.get("BR_TOKEN") or ""
    import re
    if re.fullmatch(r"\d+:[\w-]+", tok):
        m.bot_token_enc = crypto.enc(tok)
    if st.get("BR_CHAT"):
        m.admin_ids = st["BR_CHAT"]
    if "BR_THREAD" in st:
        conf["thread"] = st["BR_THREAD"]
    if (st.get("BR_KEEP") or "").isdigit():
        conf["keep"] = int(st["BR_KEEP"])
    if "BR_CRON" in st or "BR_TIMES" in st:  # правда — в crontab, CRON_TIMES в конфиге только подпись
        cron, t = (st.get("BR_CRON") or "").strip(), (st.get("BR_TIMES") or "").strip()
        conf["schedule"] = "off" if not cron else _BY_TIMES.get(t, f"custom:{t}") if t else f"cron:{cron}"
    if "BR_UPLOAD" in st:
        conf["upload"] = st["BR_UPLOAD"] or "telegram"
    m.server_id = server.id
    m.secrets_enc = crypto.enc(json.dumps(conf))
    return await db.save(m)


@router.callback_query(F.data.startswith("br:v:"))
async def br_view(c: CallbackQuery, state: FSMContext):
    await state.clear()
    p = await db.get(db.Panel, c.data.split(":")[2])
    i = p.id
    server = await _server(p)
    if not server:
        return await show(c, "💾 <b>Backup-Restore</b>\n\nСтавится на сервер панели по SSH, а он не привязан.",
                          kb([("🖥 Сервер панели", f"pn:srv:{i}")], [("⬅️ Модификации", f"mod:p:{i}")]))
    await c.answer("Смотрю сервер…")
    st = await _status(server)
    if st.get("ERR_SSH"):
        return await show(c, f"❌ SSH: <code>{h(st['ERR_SSH'])}</code>", kb([("⬅️ К панели", f"pn:v:{i}")]))
    m = await sync(p, server, st)
    conf = _conf(m)
    about = ("Популярный бэкапер Remnawave (github.com/distillium/remnawave-backup-restore): по расписанию делает "
             "архив базы и папки панели и шлёт его <b>в своего Telegram-бота</b>. Ставлю и настраиваю его без терминала.")
    if st.get("BR_INSTALLED") != "1":
        return await show(c, f"💾 <b>Backup-Restore · {h(p.name)}</b> — не установлен\n\n{about}\n\n"
                             "Понадобится бот для бэкапов (@BotFather → /newbot) и chat ID, куда слать архивы "
                             "(по умолчанию — тебе в личку; напиши этому боту /start, чтобы он мог писать).",
                          kb([("🧰 Установить", f"br:cfg:{i}:new", "success")], [("⬅️ Модификации", f"mod:p:{i}")]))
    last = (st.get("BR_LAST") or "").split("|")
    rows = [("Версия", st.get("BR_VERSION") or "?"),
            ("Сервер", f"{server.name} ({server.host})"),
            ("Расписание", _sched_label(conf.get("schedule") or "off")),
            ("Хранить", f"{conf.get('keep', 7)} дн."),
            ("Куда", {"s3": "S3-хранилище", "google_drive": "Google Drive"}.get(conf.get("upload"), "")
             or (f"Telegram, chat {m.admin_ids}" + (f", топик {conf['thread']}" if conf.get("thread") else "")
                 if m and m.admin_ids else "Telegram не настроен — «🤖 Бот и чат»")),
            ("Архивов на сервере", st.get("BR_COUNT") or "0"),
            ("Последний", f"{last[2]} · {last[1]}" if len(last) == 3 else "ещё не было")]
    note = f"⚠️ Последняя ошибка в логе: {h(st['BR_ERR'])}" if st.get("BR_ERR") else None
    await show(c, "", kb(
        [("▶️ Бэкап сейчас", f"br:now:{i}", "success"), ("⏰ Расписание", f"br:sch:{i}")],
        [("🤖 Бот и чат", f"br:cfg:{i}:tg"), ("🗓 Срок хранения", f"br:keep:{i}")],
        [("♻️ Восстановить (терминал)", f"br:rs:{i}"), ("📋 Меню rw-backup", f"br:menu:{i}")],
        [("⬆️ Обновить скрипт", f"br:upd:{i}"), ("🗑 Удалить", f"br:del:{i}", "danger")],
        [("🚚 Переезд панели через Backup-Restore", f"br:mv:{i}", "primary")],
        [("⬅️ К панели", f"pn:v:{i}")]), card=Card(f"💾 Backup-Restore · {p.name}", rows, note=note))


# ---- установка / бот и чат
@router.callback_query(F.data.startswith("br:cfg:"))
async def br_cfg(c: CallbackQuery, state: FSMContext):
    _, _, pid, mode = c.data.split(":")
    await start_form(c, state, "br_cfg", ctx={"panel": int(pid), "mode": mode})


@form("br_cfg", "💾 Backup-Restore", [
    Field("token", "🤖 <b>Токен бота для бэкапов</b> (@BotFather → /newbot). Сообщение удалю.\n"
                   "Можно отправить «-», чтобы оставить сохранённый.", secret=True),
    Field("chat", "💬 <b>Куда слать архивы?</b> Chat ID (личка, группа <code>-100…</code>) или «-» — тебе в личку.",
          optional=True, default="-"),
    Field("thread", "🧵 ID топика в группе (если нужно) или «-»:", optional=True, default="-"),
    Field("schedule", "⏰ Как часто делать бэкап?", "choice",
          choices=[(v[0], k) for k, v in brscripts.SCHEDULES.items() if k != "off"]),
])
async def br_cfg_done(event, values, ctx):
    p = await db.get(db.Panel, ctx["panel"])
    server = await _server(p)
    m = await _mod(p.id) or db.Mod(kind=KIND, panel_id=p.id)
    tok = values["token"].strip()
    if tok in ("-", ""):
        if not m.bot_token_enc:
            return await say(event, "❌ Сохранённого токена нет — нужен токен бота.", kb([("🔁 Ещё раз", f"br:cfg:{p.id}:new")]))
        tok = crypto.dec(m.bot_token_enc)
    import re
    if not re.fullmatch(r"\d+:[\w-]+", tok):
        return await say(event, "❌ Это не похоже на токен бота (123456:ABC…).", kb([("🔁 Ещё раз", f"br:cfg:{p.id}:new")]))
    chat = (values.get("chat") or "-").strip()
    chat = str(OWNER_ID) if chat in ("-", "") else chat
    thread = (values.get("thread") or "-").strip()
    thread = "" if thread in ("-", "") else thread
    if not chat.lstrip("-").isdigit() or (thread and not thread.isdigit()):
        return await say(event, "❌ Chat ID и топик — числа.", kb([("🔁 Ещё раз", f"br:cfg:{p.id}:new")]))
    conf = {**_conf(m), "thread": thread, "schedule": values.get("schedule") or _conf(m).get("schedule") or "24h"}
    conf.setdefault("keep", 7)
    m.bot_token_enc, m.admin_ids, m.server_id = crypto.enc(tok), chat, server.id
    m.secrets_enc = crypto.enc(json.dumps(conf))
    await db.save(m)
    await _apply(event, p, server, m, fresh=ctx.get("mode") == "new")


async def _apply(event, p: db.Panel, server: db.Server, m: db.Mod, fresh: bool):
    conf = _conf(m)
    bot: Bot = event.bot
    chat = chat_id(event)
    r = await run_task(bot, chat, server, "Backup-Restore: " + ("установка" if fresh else "настройка"),
                       brscripts.install(token=crypto.dec(m.bot_token_enc), chat=m.admin_ids or str(OWNER_ID),
                                         thread=conf.get("thread", ""), schedule=conf.get("schedule", "24h"),
                                         keep=int(conf.get("keep", 7)), fresh=fresh), timeout=600)
    if r.ok:
        m.secrets_enc = crypto.enc(json.dumps({**conf, "installed": True}))
        await db.save(m)
    await say(event, ("✅ Backup-Restore настроен: " + _sched_label(conf.get("schedule", "24h")) +
                      f", хранить {conf.get('keep', 7)} дн. Нажми «▶️ Бэкап сейчас» — проверить, что архив приходит.")
              if r.ok else "❌ Не получилось — лог выше.",
              kb([("▶️ Бэкап сейчас", f"br:now:{p.id}")] if r.ok else [], [("💾 Backup-Restore", f"br:v:{p.id}"), ("🖥 К панели", f"pn:v:{p.id}")]))


async def _ctx(c: CallbackQuery):
    p = await db.get(db.Panel, c.data.split(":")[2])
    return p, await _server(p), await _mod(p.id)


@router.callback_query(F.data.startswith("br:sch:"))
async def br_schedule(c: CallbackQuery):
    parts = c.data.split(":")
    p, server, m = await _ctx(c)
    if not (m and m.bot_token_enc):
        return await c.answer("Сначала «🤖 Бот и чат»", show_alert=True)
    if len(parts) > 3:
        await c.answer()
        m.secrets_enc = crypto.enc(json.dumps({**_conf(m), "schedule": parts[3]}))
        await db.save(m)
        return await _apply(c, p, server, m, fresh=False)
    cur = _conf(m).get("schedule")
    await show(c, "⏰ <b>Расписание бэкапов</b> (время — UTC, бот пересчитает в часовой пояс сервера):",
               kb(*[[(("✅ " if k == cur else "") + v[0], f"br:sch:{p.id}:{k}")] for k, v in brscripts.SCHEDULES.items()],
                  [("⬅️ Назад", f"br:v:{p.id}")]))


@router.callback_query(F.data.startswith("br:keep:"))
async def br_keep(c: CallbackQuery):
    parts = c.data.split(":")
    p, server, m = await _ctx(c)
    if not (m and m.bot_token_enc):
        return await c.answer("Сначала «🤖 Бот и чат»", show_alert=True)
    if len(parts) > 3:
        await c.answer()
        m.secrets_enc = crypto.enc(json.dumps({**_conf(m), "keep": int(parts[3])}))
        await db.save(m)
        return await _apply(c, p, server, m, fresh=False)
    cur = int(_conf(m).get("keep", 7))
    await show(c, "🗓 <b>Сколько дней хранить архивы на сервере?</b>",
               kb([(("✅ " if d == cur else "") + f"{d} дн.", f"br:keep:{p.id}:{d}") for d in (3, 7, 14, 30)],
                  [("⬅️ Назад", f"br:v:{p.id}")]))


@router.callback_query(F.data.startswith(("br:now:", "br:upd:")))
async def br_run(c: CallbackQuery, bot: Bot):
    p, server, _ = await _ctx(c)
    now = c.data.startswith("br:now:")
    await c.answer()
    r = await run_task(bot, c.message.chat.id, server, "rw-backup " + ("backup" if now else "update"),
                       brscripts.BACKUP_NOW if now else brscripts.UPDATE, timeout=3900)
    await say(c, ("✅ Готово" + (" — архив должен прийти в чат бота backup-restore." if now else
                                 f", версия {h(r.marks.get('BR_VERSION', '?'))}.")) if r.ok else "❌ Ошибка — лог выше.",
              kb([("💾 Backup-Restore", f"br:v:{p.id}")]))


async def _term(c: CallbackQuery, bot: Bot, cmd: str, title: str):
    p, server, _ = await _ctx(c)
    await c.answer()
    try:
        await terminal.start(bot, c.message.chat.id, c.from_user.id, server, cmd, title)
    except Exception as e:  # noqa: BLE001
        await say(c, f"❌ {h(type(e).__name__)}: {h(e)}")


@router.callback_query(F.data.startswith("br:rs:"))
async def br_restore(c: CallbackQuery, bot: Bot):
    await _term(c, bot, brscripts.RESTORE_CMD, "rw-backup restore")


@router.callback_query(F.data.startswith("br:menu:"))
async def br_menu(c: CallbackQuery, bot: Bot):
    await _term(c, bot, brscripts.MENU_CMD, "rw-backup")


@router.callback_query(F.data.startswith("br:del:"))
async def br_delete(c: CallbackQuery, bot: Bot):
    parts = c.data.split(":")
    p, server, m = await _ctx(c)
    if len(parts) < 4:
        return await show(c, "🗑 <b>Удалить Backup-Restore?</b>\nУберу cron, команду rw-backup и папку скрипта. "
                             "Архивы на сервере перенесу в /opt/vpn-master-backup. Панель не трогаю.",
                          kb([("🗑 Удалить", f"br:del:{p.id}:y", "danger")], [("✖️ Отмена", f"br:v:{p.id}")]))
    await c.answer()
    r = await run_task(bot, c.message.chat.id, server, "Удаление backup-restore", brscripts.REMOVE)
    if r.ok and m:
        await db.delete(m)
    await say(c, "✅ Удалён." if r.ok else "❌ Ошибка — лог выше.", kb([("🖥 К панели", f"pn:v:{p.id}")]))


# ------------------------------------------------------------------ 🚚 переезд панели через Backup-Restore
# Их скрипт делает бэкап на старом сервере → архив сохраняется в боте → заливается на новый сервер →
# там ставится их скрипт с тем же config.env и cron → их же restore (на вопросы отвечает бот).
# Дальше — общий хвост переезда vpn-master: DNS, прокси/сертификаты, ноды, остановка старой.
from .servers import SERVER_FIELDS, ensure_server  # noqa: E402


def _store(pid: int):
    from ..config import DATA_DIR
    d = DATA_DIR / "br-moves" / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.callback_query(F.data.regexp(r"^br:mv:\d+$"))
async def br_move(c: CallbackQuery, state: FSMContext):
    p = await db.get(db.Panel, c.data.split(":")[2])
    if not await panel_mod(p.id):
        return await c.answer("Backup-Restore не установлен на сервере панели", show_alert=True)
    await start_form(c, state, "brm_target", ctx={"pid": p.id})


@form("brm_target", "🚚 Переезд через Backup-Restore", [dataclasses.replace(
    SERVER_FIELDS[0], prompt="🖥 <b>На какой сервер переносим панель?</b> Выбери из списка или добавь новый:")]
    + SERVER_FIELDS[1:])
async def brm_target_done(event, values, ctx):
    p = await db.get(db.Panel, ctx["pid"])
    try:
        new = await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("⬅️ Backup-Restore", f"br:v:{p.id}")]))
    old = await db.get(db.Server, p.server_id)
    if not new or new.id == old.id:
        return await say(event, "Нужен другой сервер с SSH.", kb([("⬅️ Backup-Restore", f"br:v:{p.id}")]))
    await say(event, f"🚚 <b>Переезд {h(p.name)} через Backup-Restore</b>: {h(old.name)} → <b>{h(new.name)}</b> ({h(new.host)})\n\n"
                     "1. На старом сервере: бэкенд панели остановлю, <code>rw-backup backup</code> — архив придёт и в их бота.\n"
                     "2. Архив сохраню у себя (в боте) и залью на новый сервер.\n"
                     "3. На новом: Docker, их скрипт с тем же config.env и cron, <code>rw-backup restore</code> — "
                     "на вопросы скрипта отвечу сам (локальный файл → этот архив → панель: всё).\n"
                     "4. DNS, прокси и сертификаты, ноды пускают новый IP.\n"
                     "5. Старую панель выключу только по кнопке, есть отмена.\n\n"
                     "В архиве — то, что кладёт их скрипт: база (пользователи, подписки, профили, ноды, хосты, сквады, "
                     "настройки) и папка панели. Link Extractor переедет отдельно, данными из его папки.",
              kb([("🚚 Начать", f"br:mvgo:{p.id}:{new.id}", "success")], [("✖️ Отмена", f"br:v:{p.id}")]))


@router.callback_query(F.data.startswith("br:mvgo:"))
async def br_move_go(c: CallbackQuery, bot: Bot):
    from ..panelscripts import PANEL_UNFREEZE
    from .pbak import after_restore
    _, _, pid, sid = c.data.split(":")
    p, new = await db.get(db.Panel, pid), await db.get(db.Server, sid)
    old = await db.get(db.Server, p.server_id)
    chat = c.message.chat.id
    await c.answer("Поехали 🚚")

    async def fail(text):
        await run_task(bot, chat, old, "Возвращаю старую панель", PANEL_UNFREEZE)
        await say(c, f"❌ {text} Старая панель снова работает.",
                  kb([("🔁 Ещё раз", f"br:mv:{p.id}"), ("⬅️ Backup-Restore", f"br:v:{p.id}")]))

    r = await run_task(bot, chat, old, "Backup-Restore: бэкап для переезда", brscripts.backup_for_move(), timeout=3900)
    if not r.ok or not r.marks.get("BR_FILE"):
        return await fail("Бэкап не сделан — лог выше.")
    remote = r.marks["BR_FILE"]
    name = remote.rsplit("/", 1)[-1]
    local = _store(p.id) / name
    try:
        await ssh.download(old, remote, str(local))
        r2 = await run_task(bot, chat, new, "Backup-Restore на новом сервере",
                            brscripts.prepare_target(r.marks.get("BR_CONF", ""), r.marks.get("BR_CRONL", "")), timeout=600)
        if not r2.ok:
            return await fail("Не поставил Backup-Restore на новый сервер — лог выше.")
        target = f"{brscripts.DIR}/backup/{name}"
        await ssh.upload(new, str(local), target)
    except Exception as e:  # noqa: BLE001
        return await fail(f"Не перекинул архив: <code>{h(e)}</code>.")
    r3 = await run_task(bot, chat, new, "rw-backup restore (ответы — автоматически)", brscripts.restore_moved(target),
                        timeout=3900)
    if not r3.ok:
        return await fail("Восстановление на новом сервере не прошло — лог выше.")
    m = await _mod(p.id)
    if m:
        m.server_id = new.id
        m.secrets_enc = crypto.enc(json.dumps({**_conf(m), "moved_from": old.id, "installed": True}))
        await db.save(m)
    size = local.stat().st_size / 1024 / 1024
    await after_restore(c, bot, p, old, new, True,
                        f"✅ Панель восстановлена их скриптом на {h(new.name)}. Архив ({size:.1f} МБ) сохранён в боте.",
                        engine="br")


async def move_to(bot: Bot, chat: int, p: db.Panel, new: db.Server, saved: tuple = ("", "")) -> str | None:
    """Переезд нашим бэкапом: Backup-Restore (если стоит) — на новый сервер с теми же настройками.
    saved — его config.env и cron из нашего архива (если старый сервер уже недоступен)."""
    m = await panel_mod(p.id)
    if (not m and not saved[0]) or (m and m.server_id == new.id):
        return None
    m = m or db.Mod(kind=KIND, panel_id=p.id, secrets_enc=crypto.enc(json.dumps({"installed": True})))
    old = await db.get(db.Server, m.server_id) if m.server_id else None
    from ..scripts import _script
    try:
        if not old:
            raise RuntimeError
        _, out = await ssh.run(old, _script(
            f'mark C "$(base64 -w0 {brscripts.DIR}/config.env 2>/dev/null)"\n'
            f'mark L "$(crontab -l 2>/dev/null | grep -F \'{brscripts.DIR}/backup-restore.sh backup\' | base64 -w0)"\n'), timeout=60)
        mk = dict(MARK_RE.findall(out))
    except Exception:  # noqa: BLE001
        mk = {}
    conf, cron = mk.get("C") or saved[0], mk.get("L") or saved[1]
    if not conf:
        return "💾 Backup-Restore не перенёс: не прочитал его config.env — поставь заново из 🧩 Модификаций"
    r2 = await run_task(bot, chat, new, "Backup-Restore на новом сервере",
                        brscripts.prepare_target(conf, cron), timeout=600)
    if not r2.ok:
        return "💾 Backup-Restore не поставился на новый сервер — поставь из 🧩 Модификаций"
    m.server_id = new.id
    conf2 = {**_conf(m), "installed": True}
    if old:
        conf2["moved_from"] = old.id
    m.secrets_enc = crypto.enc(json.dumps(conf2))
    await db.save(m)
    return "💾 Backup-Restore переехал с теми же настройками (на старом выключу вместе со старой панелью)"


async def cleanup_old(bot: Bot, chat: int, p: db.Panel, old: db.Server) -> None:
    """Старая панель остановлена — убрать там cron Backup-Restore, чтобы не слал бэкапы пустой панели."""
    m = await _mod(p.id)
    if m and _conf(m).get("moved_from") == old.id:
        await run_task(bot, chat, old, "Backup-Restore на старом сервере — выключаю", brscripts.REMOVE)
        conf = _conf(m)
        conf.pop("moved_from", None)
        m.secrets_enc = crypto.enc(json.dumps(conf))
        await db.save(m)


async def undo_move(bot: Bot, chat: int, p: db.Panel, new: db.Server) -> None:
    m = await _mod(p.id)
    if m and _conf(m).get("moved_from"):
        conf = _conf(m)
        m.server_id = conf.pop("moved_from")
        m.secrets_enc = crypto.enc(json.dumps(conf))
        await db.save(m)
        await run_task(bot, chat, new, "Backup-Restore на новом сервере — убираю", brscripts.REMOVE)

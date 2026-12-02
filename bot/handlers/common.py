"""Главное меню, помощь, бэкап бота, кнопки терминала."""
import asyncio
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from .. import backup, config, db, selfupdate, terminal
from ..forms import form
from ..ui import Card, card_html, h, kb, say, show

router = Router(name="common")


async def main_card() -> Card:
    st = selfupdate.status()
    return Card("🛰 VPN Master", [
        ("🖥 Серверов", str(await db.count(db.Server))), ("🌊 Панелей", str(await db.count(db.Panel))),
        ("🛰 Нод", str(await db.count(db.Node))), ("🤖 Ботов Bedolaga", str(await db.count(db.Bedolaga))),
        ("🔑 SSH-ключей", str(await db.count(db.SshKey))),
        ("📣 Профилей Ads", str(await db.count(db.AdsProfile))),
        ("☁️ Cloudflare", str(await db.count(db.CfAccount))),
        ("🧦 Прокси", str(await db.count(db.ProxyServer))),
    ], footer=f"версия {st.get('commit', '?')}" if st else None)


async def main_text() -> str:
    return card_html(await main_card())


MAIN_KB = kb([("📦 Установка", "inst"), ("🛠 Управление", "mng")],
             [("🖥 Серверы", "srv:list"), ("🔑 SSH-ключи", "key:list")],
             [("☁️ Cloudflare", "cf", "primary"), ("📣 Telegram Ads", "ads", "primary")],
             [("⚙️ Бот", "bot")],
             [("❓ Помощь", "help")])


@router.message(CommandStart())
@router.message(Command("menu"))
async def start(m: Message, state: FSMContext):
    await state.clear()
    await show(m, await main_text(), MAIN_KB, card=await main_card())


@router.callback_query(F.data == "menu")
async def menu(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(c, await main_text(), MAIN_KB, card=await main_card())


@router.callback_query(F.data == "help")
async def help_(c: CallbackQuery):
    await show(c, "❓ <b>Как пользоваться</b>\n\n"
                  "<b>📦 Установка</b> — Remnawave (подписка здесь или на отдельном сервере, Link Extractor по желанию, "
                  "Caddy/Nginx, защита по docs.rw) и Bedolaga Bot (с панелью или отдельно, кабинет по желанию).\n\n"
                  "<b>🖥 Серверы</b> — добавление (IP, пользователь, пароль или ключ), состояние, терминал, "
                  "безопасность: UFW, IPv6, ping, BBR, SSH-порт, вход по ключу/паролю.\n\n"
                  "<b>🧦 Прокси-серверы</b> — HTTPS-прокси (TLS + логин/пароль) для браузерного расширения; "
                  "бот отдаёт их список через свой веб-сервер (⚙️ Бот → 🌐 Веб-сервер).\n\n"
                  "<b>☁️ Cloudflare</b> — аккаунты (API Token или Global API Key), зоны, DNS-записи всех типов: добавить, "
                  "изменить, удалить, proxy вкл/выкл.\n\n"
                  "<b>📣 Telegram Ads</b> — профили с API-токенами (несколько аккаунтов), объявления: создание, пауза, бюджет, "
                  "правка, копия в другой профиль, 🤖 авто-CPM по показам, статистика, отчёты, связанные аккаунты, аудитории.\n\n"
                  "<b>🛠 Управление</b>\n"
                  "• Панели (привязаны к серверу): подключить существующую (найду на сервере), ноды — установить "
                  "(self-steal, профиль, сквад, хосты, WARP по желанию) или подключить с сервера, хосты, профили, сквады, "
                  "доступ к API, 🩹 фикс reverse proxy, Caddy ⇄ Nginx, защита панели, 🔗 Link Extractor (вход через Telegram или пароль), 💾 Backup-Restore (distillium), "
                  "💾 бэкапы панели (создать, загрузить файл, восстановить, автобэкап), 🚚 переезд панели на другой сервер, "
                  "WARP — в карточке ноды, обновления\n"
                  "• Bedolaga (привязан к серверу): подключить существующего, статус, логи, .env, доступ к панели, кабинет, обновления\n\n"
                  "<b>🔑 SSH-ключи</b> — загрузка из файла, раздача по серверам, «на все серверы + вход по ключу». "
                  "Всё в PostgreSQL, секреты зашифрованы.\n\n"
                  "<b>⚙️ Бот</b> — бэкап самого бота (это не бэкап панели!) и автообновление из git.\n\n"
                  "<b>💻 Терминал</b> — живая SSH-сессия на сервере прямо в чате: пишешь команду сообщением, "
                  "бот отправляет её на сервер и показывает экран. Нужен для установщиков с вопросами "
                  "и ручной работы. Открыть: /term или Серверы → сервер → 💻 Терминал.\n\n"
                  "Команды: /menu — меню, /cancel — отменить ввод, /term — открыть/закрыть терминал.",
               kb([("⬅️ Назад", "menu")]))


@router.message(Command("cancel"))
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Отменено.", reply_markup=MAIN_KB)


# ------------------------------------------------------------------ бэкап бота
class Restore(StatesGroup):
    waiting = State()
    confirm = State()


BACKUP_HOURS = ["0", "6", "12", "24", "72"]


@router.callback_query(F.data == "bot")
async def bot_menu(c: CallbackQuery):
    st = selfupdate.status()
    ver = f"<code>{h(st.get('commit', '?'))}</code> {h(st.get('subject', ''))}" if st else "updater не запущен"
    await show(c, f"⚙️ <b>Бот</b>\nВерсия: {ver}",
               kb([("💾 Бэкап бота", "bk"), ("🔄 Обновление", "su")],
                  [("🌐 Веб-сервер (API для расширения)", "bw")],
                  [("🚚 Умный переезд на другой сервер", "mig", "primary")], [("⬅️ Меню", "menu")]))


# ------------------------------------------------------------------ 🚚 умный переезд
@router.callback_query(F.data == "mig")
async def mig_menu(c: CallbackQuery, state: FSMContext):
    from ..forms import start_form
    await start_form(c, state, "migrate", preset={"server": "new"})


def _mig_fields():
    from .servers import SERVER_FIELDS
    return SERVER_FIELDS


@form("migrate", "🚚 Умный переезд бота", _mig_fields())
async def mig_done(event, values, ctx):
    from .servers import ensure_server
    try:
        s = await ensure_server(event, values)
    except RuntimeError as e:
        return await say(event, f"❌ {h(e)}", kb([("🔁 Ещё раз", "mig")]))
    await say(event, f"🚚 <b>Переезд на {h(s.host)}</b>\n\n"
                     "1. Свежий бэкап бота (копия придёт сюда).\n"
                     "2. На новом сервере: Docker, код бота, сборка, PostgreSQL.\n"
                     "3. Перенос бэкапа и восстановление базы с ключом шифрования.\n"
                     "4. Переключение: этот бот замолкает, запускается новый. Если новый не поднимется — "
                     "этот вернётся сам.\n\n"
                     "Займёт 3–10 минут. Пока идёт переезд, кнопки могут не отвечать.",
              kb([("🚚 Переехать", f"mig:go:{s.id}", "success")], [("✖️ Отмена", "bot")]))


@router.callback_query(F.data.startswith("mig:go:"))
async def mig_go(c: CallbackQuery):
    from .. import migrate
    s = await db.get(db.Server, c.data.split(":")[2])
    if not s:
        return await c.answer("Сервер не найден", show_alert=True)
    await c.answer("Поехали 🚚")
    asyncio.create_task(migrate.migrate(c.bot, c.message.chat.id, s))


RESULT = {"idle": "ещё не проверял", "uptodate": "✅ последняя версия", "available": "🆕 есть обновление",
          "updating": "⏳ обновляется…", "updated": "✅ обновлён", "failed": "❌ сборка упала, откатился",
          "error": "⚠️ ошибка"}


@router.callback_query(F.data == "su")
async def su_menu(c: CallbackQuery):
    st = selfupdate.status()
    minutes = int(await db.setting("autoupdate_interval", "60") or 0)
    if not st:
        text = ("🔄 <b>Автообновление бота</b>\n\n⚠️ Контейнер <code>vpn-master-updater</code> не отвечает.\n"
                "Обнови один раз вручную на сервере, дальше бот будет обновляться сам:\n"
                "<code>cd /opt/vpn-master && git pull && docker compose up -d --build</code>")
    else:
        checked = st.get("checked")
        when = datetime.fromtimestamp(float(checked), timezone.utc).strftime("%d.%m %H:%M UTC") if checked else "—"
        msg = st.get("message", "")
        if st.get("result") == "available":
            msg = "\n" + "\n".join("• " + x for x in msg.split(";") if x)
        text = (f"🔄 <b>Автообновление бота</b> (git → пересборка)\n\n"
                f"Версия: <code>{h(st.get('commit'))}</code> {h(st.get('subject', ''))}\n"
                f"Проверка: {h(when)} — {RESULT.get(st.get('result'), h(st.get('result')))} {h(msg)}\n"
                f"Ветка: <code>{h(await db.setting('autoupdate_branch', 'main'))}</code>")
    rows = [[("🔍 Проверить", "su:check"), ("⬆️ Обновить сейчас", "su:now")],
            [(("✅ " if minutes == m else "") + label, f"su:i:{m}") for label, m in selfupdate.INTERVALS[:3]],
            [(("✅ " if minutes == m else "") + label, f"su:i:{m}") for label, m in selfupdate.INTERVALS[3:]],
            [("📜 Лог", "su:log"), ("⬅️ Назад", "bot")]]
    auto = ("выкл" if not minutes else "⚡ сразу после коммита (проверка раз в минуту)" if minutes == 1
            else f"каждые {minutes} мин")
    await show(c, text + f"\n\nАвтоматически: {auto}\n<i>Пока бот что-то ставит на сервере, автообновление ждёт.</i>",
               kb(*rows))


@router.callback_query(F.data.startswith("su:i:"))
async def su_interval(c: CallbackQuery):
    await db.set_setting("autoupdate_interval", c.data.split(":")[2])
    await selfupdate.sync_files()
    await su_menu(c)


@router.callback_query(F.data.in_({"su:check", "su:now"}))
async def su_go(c: CallbackQuery):
    selfupdate.request("check" if c.data == "su:check" else "update")
    await c.answer("Запрос отправлен updater-у — через ~20 сек обнови экран" +
                   (". Если есть новое, бот перезапустится и напишет." if c.data == "su:now" else ""), show_alert=True)


@router.callback_query(F.data == "su:log")
async def su_log(c: CallbackQuery):
    await say(c, f"<pre>{h(selfupdate.log_tail()[-3500:]) or 'лог пуст'}</pre>", kb([("⬅️ Назад", "su")]))


async def notify_if_updated(bot: Bot) -> None:
    await selfupdate.sync_files()
    st = selfupdate.status()
    commit = st.get("commit")
    last = await db.setting("last_commit")
    from .linkext import sync_all
    msg = None
    head = ""
    if commit and commit != last:
        await db.set_setting("last_commit", commit)
        if last:
            head = (f"🔄 Бот обновлён: <code>{h(last)}</code> → <code>{h(commit)}</code>\n"
                    f"{h(st.get('subject', ''))}")
            le_panels = [p for p in await db.all_(db.Panel) if p.link_extractor]
            try:
                msg = await bot.send_message(config.OWNER_ID, head + ("\n\n⏳ Обновляю встроенный Link Extractor…"
                                                                      if le_panels else ""))
            except Exception:  # noqa: BLE001
                pass
    # экстрактор — часть бота: его версия всегда = версия бота
    lines = await sync_all()
    if msg:
        try:
            await msg.edit_text(head + ("\n\n" + "\n".join(lines) if lines else ""))
        except Exception:  # noqa: BLE001
            pass
    elif lines:
        try:
            await bot.send_message(config.OWNER_ID, "\n".join(lines), disable_notification=True)
        except Exception:  # noqa: BLE001
            pass


@router.callback_query(F.data == "bk")
async def bk_menu(c: CallbackQuery):
    from .. import dest
    hours = await db.setting("backup_hours", "24")
    last = await db.setting("backup_last")
    await show(c, "💾 <b>Бэкап бота</b>\n\n"
                  "Архив: полный дамп PostgreSQL (серверы, ключи, панели, настройки) + master.key.\n"
                  "⚠️ В архиве ключ расшифровки — храни его как пароли.\n\n"
                  f"Автобэкап: {'выкл' if hours == '0' else f'каждые {hours} ч'}\n"
                  f"Последний: {h(last or '—')}\n"
                  f"Хранить на сервере бота: {backup.policy_text(await backup.keep_policy('bk_keep', 10))}",
               kb([("💾 Сделать сейчас", "bk:now"), ("♻️ Восстановить", "bk:res")],
                  [("🗂 Сколько хранить", "keep:bk")],
                  [("📬 Куда слать: " + dest.label(await dest.get("bot")), "dst:bot:bk")],
                  [(("✅ " if hours == x else "") + ("выкл" if x == "0" else f"{x}ч"), f"bk:h:{x}") for x in BACKUP_HOURS],
                  [("⬅️ Назад", "bot")]))


async def send_backup(bot: Bot) -> None:
    from .linkext import backup_all
    path = await backup.make(await backup_all())
    pol = await backup.keep_policy("bk_keep", 10)
    backup.prune(list(path.parent.glob("vpn-master-*.tar.gz")), pol["keep"], pol["days"])
    from .. import dest
    await dest.send_file(bot, "bot", path, caption=f"💾 Бэкап vpn-master · {path.stat().st_size // 1024} КБ\n"
                                                    "Внутри ключ шифрования — не пересылай.")
    await db.set_setting("backup_last", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))


@router.callback_query(F.data == "bk:now")
async def bk_now(c: CallbackQuery, bot: Bot):
    await c.answer("Делаю бэкап…")
    try:
        await send_backup(bot)
    except Exception as e:  # noqa: BLE001
        await say(c, f"❌ {h(e)}")


@router.callback_query(F.data.startswith("bk:h:"))
async def bk_hours(c: CallbackQuery):
    await db.set_setting("backup_hours", c.data.split(":")[2])
    await bk_menu(c)


@router.callback_query(F.data == "bk:res")
async def bk_restore(c: CallbackQuery, state: FSMContext):
    await state.set_state(Restore.waiting)
    await show(c, "♻️ Пришли файл бэкапа <code>vpn-master-*.tar.gz</code> одним сообщением.",
               kb([("✖️ Отмена", "f:x")]))


@router.message(Restore.waiting, F.document)
async def bk_got_file(m: Message, state: FSMContext, bot: Bot):
    path = config.DATA_DIR / "restore-upload.tar.gz"
    await bot.download(m.document, destination=path)
    await state.set_state(Restore.confirm)
    await m.answer("⚠️ Текущие данные бота будут <b>заменены</b> данными из бэкапа. Продолжить?",
                   reply_markup=kb([("♻️ Да, восстановить", "bk:resok"), ("✖️ Отмена", "f:x")]))


@router.callback_query(Restore.confirm, F.data == "bk:resok")
async def bk_restore_ok(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer("Восстанавливаю…")
    try:
        await backup.restore(config.DATA_DIR / "restore-upload.tar.gz")
    except Exception as e:  # noqa: BLE001
        return await say(c, f"❌ Не вышло: <code>{h(e)}</code>")
    finally:
        (config.DATA_DIR / "restore-upload.tar.gz").unlink(missing_ok=True)
    await say(c, "✅ Бэкап восстановлен.", MAIN_KB)


async def autobackup_loop(bot: Bot) -> None:
    while True:
        await asyncio.sleep(600)
        try:
            hours = int(await db.setting("backup_hours", "24") or 0)
            if hours <= 0:
                continue
            last = await db.setting("backup_ts")
            now = datetime.now(timezone.utc).timestamp()
            if last and now - float(last) < hours * 3600:
                continue
            await db.set_setting("backup_ts", str(now))
            await send_backup(bot)
        except Exception as e:  # noqa: BLE001
            try:
                await bot.send_message(config.OWNER_ID, f"⚠️ Автобэкап не удался: <code>{h(e)}</code>")
            except Exception:  # noqa: BLE001
                pass


# ------------------------------------------------------------------ терминал
KEYS = {"enter": "\r", "ctrlc": "\x03", "up": "\x1b[A", "down": "\x1b[B"}


@router.callback_query(F.data.startswith("term:"))
async def term_key(c: CallbackQuery):
    parts = c.data.split(":")
    if parts[1] == "close":
        await terminal.stop(c.from_user.id)
        return await c.answer("Терминал закрыт")
    data = parts[2] if parts[1] == "k" else KEYS.get(parts[1], "")
    ok = terminal.send(c.from_user.id, data)
    await c.answer("" if ok else "Терминал уже закрыт")


@router.message(Command("term"))
async def term_cmd(m: Message):
    if terminal.active(m.from_user.id):
        await terminal.stop(m.from_user.id)
        return await m.answer("💻 Терминал закрыт.")
    servers = await db.all_(db.Server)
    if not servers:
        return await m.answer("💻 Терминал — SSH-сессия на сервере прямо в чате. Сначала добавь сервер.",
                              reply_markup=kb([("➕ Добавить сервер", "srv:add")]))
    await m.answer("💻 <b>Терминал</b>\nЖивая SSH-сессия на сервере прямо в чате: пишешь команды сообщениями, "
                   "бот показывает экран. Кнопки снизу — Enter, Ctrl+C, стрелки.\nНа какой сервер?",
                   reply_markup=kb(*[[(f"💻 {s.name} · {s.host}", f"srv:term:{s.id}")] for s in servers]))


@router.message(F.text, lambda m: terminal.active(m.from_user.id))
async def term_input(m: Message):
    terminal.send(m.from_user.id, m.text + "\r")
    try:
        await m.delete()
    except Exception:  # noqa: BLE001
        pass


# ---- 📬 куда слать бэкапы (личка / группа с топиком)
class Dest(StatesGroup):
    chat = State()


@router.callback_query(F.data.startswith("dst:"))
async def dst_menu(c: CallbackQuery, state: FSMContext):
    from .. import dest
    _, kind, back, *rest = c.data.split(":")
    if rest and rest[0] == "me":
        await dest.set_(kind, None, None)
    elif rest and rest[0] == "set":
        await state.set_state(Dest.chat)
        await state.update_data(kind=kind, back=back)
        return await show(c, "📬 Пришли <b>ID чата</b> (группа — <code>-100…</code>) и, если нужен топик, его ID через пробел.\n"
                             "Например: <code>-1001234567890 24393</code>\n\n"
                             "Можно переслать сюда сообщение из группы — возьму ID чата (топик тогда не задаётся). "
                             "ID топика — число в ссылке на сообщение: t.me/c/…/<b>24393</b>/… "
                             "Бот должен быть в группе и иметь право писать.", kb([("✖️ Отмена", f"dst:{kind}:{back}")]))
    d = await dest.get(kind)
    await show(c, f"📬 <b>{h(dest.KINDS.get(kind, kind))}</b>\nСейчас: {h(dest.label(d))}",
               kb([("👤 Мне в личку", f"dst:{kind}:{back}:me"), ("👥 В группу / топик", f"dst:{kind}:{back}:set")],
                  [("⬅️ Назад", _BACKS.get(back, "bot") if not back.startswith("pb") else f"pb:au:{back[2:]}")]))


_BACKS = {"bk": "bk", "ap": "ads"}


@router.message(Dest.chat)
async def dst_got(m: Message, state: FSMContext, bot: Bot):
    from .. import dest
    data = await state.get_data()
    await state.clear()
    chat = thread = None
    if m.forward_origin is not None and getattr(m.forward_origin, "chat", None):
        chat = m.forward_origin.chat.id
    else:
        parts = (m.text or "").split()
        if parts and parts[0].lstrip("-").isdigit():
            chat = int(parts[0])
            thread = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    back = f"dst:{data['kind']}:{data['back']}"
    if not chat:
        return await say(m, "❌ Не понял ID чата.", kb([("🔁 Ещё раз", back + ":set")]))
    try:
        await bot.send_message(chat, "✅ vpn-master: сюда будут приходить бэкапы — " + h(dest.KINDS.get(data["kind"], "")),
                               message_thread_id=thread, disable_notification=True)
    except Exception as e:  # noqa: BLE001
        return await say(m, f"❌ Не могу написать в этот чат: <code>{h(e)}</code>\nДобавь бота в группу и дай право писать.",
                         kb([("🔁 Ещё раз", back + ":set")]))
    await dest.set_(data["kind"], chat, thread)
    await say(m, f"✅ Бэкапы будут приходить: {h(dest.label(await dest.get(data['kind'])))}", kb([("⬅️ Назад", back)]))


# ---- политика хранения бэкапов (общий экран): keep:<вид>[:<id>][:k|d:<значение>]
KEEP_KINDS = {
    "bk": ("💾 Бэкапы бота vpn-master", lambda i: "bk_keep", 10, "bk"),
    "pb": ("🗄 Бэкапы vpn-master панели", lambda i: f"pbak_keep:{i}", 10, None),
}
KEEP_COUNTS = [3, 5, 10, 20, 50, 0]
KEEP_DAYS = [0, 7, 14, 30, 90]


@router.callback_query(F.data.startswith("keep:"))
async def keep_menu(c: CallbackQuery):
    parts = c.data.split(":")
    kind = parts[1]
    ident = parts[2] if kind == "pb" else ""
    rest = parts[3:] if kind == "pb" else parts[2:]
    title, key_of, default, back = KEEP_KINDS[kind]
    key = key_of(ident)
    if rest:
        if rest[0] == "k":
            await backup.set_keep_policy(key, keep=int(rest[1]))
        elif rest[0] == "d":
            await backup.set_keep_policy(key, days=float(rest[1]))
        elif rest[0] == "m":
            pol = await backup.keep_policy(key, default)
            raw = await db.setting(key)
            import json as _j
            d = _j.loads(raw) if raw else {}
            d["manual"] = not d.get("manual", False)
            await db.set_setting(key, _j.dumps({**pol, **d}))
        if kind == "pb":
            from .. import panelbak
            panelbak.prune_now(int(ident), await panelbak.keep_conf(int(ident)))
        else:
            from pathlib import Path
            pol = await backup.keep_policy(key, default)
            backup.prune(list(Path(config.DATA_DIR).glob("**/vpn-master-*.tar.gz")), pol["keep"], pol["days"])
    pol = await backup.keep_policy(key, default)
    raw = await db.setting(key)
    import json as _j
    manual = bool((_j.loads(raw) if raw else {}).get("manual"))
    pre = f"keep:{kind}:{ident}:" if kind == "pb" else f"keep:{kind}:"
    rows = [[((("✅ " if pol["keep"] == n else "") + (f"{n}" if n else "все")), f"{pre}k:{n}") for n in KEEP_COUNTS],
            [((("✅ " if pol["days"] == d else "") + (f"{d} дн." if d else "без срока")), f"{pre}d:{d}") for d in KEEP_DAYS]]
    if kind == "pb":
        rows.append([(("✅" if manual else "⬜") + " Чистить и ручные бэкапы", f"{pre}m:1")])
    rows.append([("⬅️ Назад", back or f"pb:l:{ident}")])
    await show(c, f"🗂 <b>{title}: сколько хранить локально</b>\n\nСейчас: {backup.policy_text(pol)}"
                  + ("" if kind != "pb" else ("; ручные — тоже" if manual else "; ручные — пока не удалишь сам")) +
                  ".\nСамый свежий бэкап не удаляется никогда. Лишние удаляются сразу и после каждого нового бэкапа.\n\n"
                  "Сколько штук:\n\nНе старше:", kb(*rows))

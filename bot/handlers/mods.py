"""«Модификации» панели (Link Extractor) и экран WARP-native ноды (открывается из карточки ноды)."""
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery

from .. import db, le_api, scripts, xray
from ..rw_api import RwError, for_panel
from ..runner import run_task
from ..ui import h, kb, say, show

router = Router(name="mods")


async def _mod(kind: str, panel_id=None, node_id=None) -> db.Mod | None:
    where = [db.Mod.kind == kind]
    if panel_id:
        where.append(db.Mod.panel_id == int(panel_id))
    if node_id:
        where.append(db.Mod.node_id == int(node_id))
    rows = await db.all_(db.Mod, *where)
    return rows[0] if rows else None


@router.callback_query(F.data == "mod")
async def mods_menu(c: CallbackQuery):  # старый общий экран — оставлен для старых кнопок
    panels = await db.all_(db.Panel)
    rows = [[(f"🖥 {p.name}", f"mod:p:{p.id}")] for p in panels] or [[("Панелей нет", "noop")]]
    rows.append([("⬅️ Назад", "mng")])
    await show(c, "🧩 <b>Модификации</b>\n\nНа панель: 🔗 Link Extractor (управление прямо здесь), "
                  "💾 Backup-Restore (свой бот для бэкапов).\n"
                  "На ноду: 🌐 WARP-native.\n\nВыбери панель:", kb(*rows))


@router.callback_query(F.data.startswith("mod:p:"))
async def mods_panel(c: CallbackQuery):
    p = await db.get(db.Panel, c.data.split(":")[2])
    le = le_api.conf_of(await le_api.mod_for(p.id), p)
    i = p.id
    from .brmod import sync
    server = await db.get(db.Server, p.server_id) if p.server_id else None
    if server:
        await c.answer("Проверяю сервер…")
    br = await sync(p, server) if server else None
    await show(c, f"🧩 <b>Модификации · {h(p.name)}</b>\n\n"
                  "🔗 <b>Link Extractor</b> — сторонние ключи в подписках, группы стран, заглушки.\n"
                  "💾 <b>Backup-Restore</b> (distillium) — архивы панели по расписанию в своего Telegram-бота.\n\n"
                  "✅ — стоит (кнопка есть в карточке панели), ⬜ — нажми, чтобы установить. "
                  "Если что-то уже стоит на сервере, бот подхватит это сам.\nWARP — в карточке ноды.",
               kb([("✅ 🔗 Link Extractor" if le or p.link_extractor else "⬜ 🔗 Link Extractor — установить", f"lx:v:{i}")],
                  [("✅ 💾 Backup-Restore" if br else "⬜ 💾 Backup-Restore — установить", f"br:v:{i}")],
                  [("⬅️ К панели", f"pn:v:{i}")]))


def _panel_server_required(p, server):
    if not server:
        return "У панели не привязан сервер с SSH — модификации ставятся по SSH."
    return None


# ------------------------------------------------------------------ WARP-native (на ноду)
@router.callback_query(F.data.startswith("mod:n:"))
async def warp_view(c: CallbackQuery):
    n = await db.get(db.Node, c.data.split(":")[2])
    i = n.id
    server = await db.get(db.Server, n.server_id) if n.server_id else None
    if not server:
        return await show(c, f"🌐 <b>WARP · {h(n.name)}</b>\n\nWARP ставится на сервер ноды по SSH, а у этой ноды "
                             "сервер не привязан. Привяжи его (выбери из «🖥 Серверы» или добавь новый) и вернись сюда.",
                          kb([("🖥 Привязать сервер", f"nd:srv:{i}", "success")], [("⬅️ К ноде", f"nd:v:{i}")]))
    rows = []
    if not n.warp:
        rows.append([("🌐 Поставить: через WARP только AI и стриминг", f"wp:go:{i}:list", "success")])
        rows.append([("🌐 Поставить: весь трафик через WARP", f"wp:go:{i}:all")])
    else:
        rows.append([("➕ warp-out: AI/стриминг", f"wp:add:{i}:list"), ("➕ warp-out: весь трафик", f"wp:add:{i}:all")])
        rows.append([("➖ Убрать warp-out из профиля", f"wp:rmout:{i}"), ("📊 Статус", f"wp:st:{i}")])
        rows.append([("🗑 Удалить WARP с сервера", f"wp:del:{i}", "danger")])
    rows.append([("⬅️ К ноде", f"nd:v:{i}")])
    await show(c, f"🌐 <b>WARP · {h(n.name)}</b> {'✅ стоит' if n.warp else '— не стоит'}\n"
                  f"Сервер: {h(server.name)} ({h(server.host)})\n\n"
                  "Ставлю distillium/warp-native сам, без терминала, и добавляю в профиль ноды outbound "
                  "<code>warp-out</code> с правилом: только AI и стриминг или весь трафик.", kb(*rows))


@router.callback_query(F.data.startswith("wp:go:"))
async def warp_install(c: CallbackQuery):
    from .panels import _warp_auto
    _, _, i, mode = c.data.split(":")
    n = await db.get(db.Node, i)
    server = await db.get(db.Server, n.server_id) if n.server_id else None
    if not server:
        return await warp_view(c)
    await c.answer("Ставлю WARP…")
    line = await _warp_auto(c, await db.get(db.Panel, n.panel_id), n, server, mode == "all")
    await say(c, line, kb([("🌐 WARP", f"mod:n:{n.id}"), ("🛰 К ноде", f"nd:v:{n.id}")]))


@router.callback_query(F.data.startswith("wp:del:"))
async def warp_uninstall(c: CallbackQuery, bot: Bot):
    n = await db.get(db.Node, c.data.split(":")[2])
    server = await db.get(db.Server, n.server_id) if n.server_id else None
    if not server:
        return await warp_view(c)
    await c.answer()
    p = await db.get(db.Panel, n.panel_id)
    if n.profile_uuid:  # сначала убираем warp-out, иначе xray ноды будет ссылаться на несуществующий интерфейс
        try:
            async with for_panel(p) as rw:
                pr = await rw.profile(n.profile_uuid)
                await rw.update_profile(n.profile_uuid, xray.remove_warp(pr["config"]))
        except (RwError, KeyError):
            pass
    r = await run_task(bot, c.message.chat.id, server, f"Удаление WARP · {n.name}", scripts.WARP_UNINSTALL_AUTO, timeout=600)
    if r.ok:
        n.warp = False
        await db.save(n)
        m = await _mod("warp", node_id=n.id)
        if m:
            await db.delete(m)
    await say(c, "✅ WARP удалён, warp-out из профиля убран." if r.ok else "❌ Не удалился — лог выше.",
              kb([("🛰 К ноде", f"nd:v:{n.id}")]))


@router.callback_query(F.data.startswith("wp:st:"))
async def warp_status(c: CallbackQuery, bot: Bot):
    n = await db.get(db.Node, c.data.split(":")[2])
    await c.answer()
    await run_task(bot, c.message.chat.id, await db.get(db.Server, n.server_id), f"WARP статус · {n.name}",
                   scripts.WARP_STATUS)


async def _patch_profile(c: CallbackQuery, n: db.Node, fn):
    p = await db.get(db.Panel, n.panel_id)
    if not n.profile_uuid:
        return await c.answer("У ноды не сохранён профиль", show_alert=True)
    try:
        rw = for_panel(p)
        pr = await rw.profile(n.profile_uuid)
        await rw.update_profile(n.profile_uuid, fn(pr["config"]))
        await rw.close()
    except (RwError, KeyError) as e:
        return await c.answer(str(e)[:190], show_alert=True)
    await c.answer("Профиль обновлён ✅", show_alert=True)


@router.callback_query(F.data.startswith("wp:add:"))
async def warp_add(c: CallbackQuery):
    _, _, i, mode = c.data.split(":")
    n = await db.get(db.Node, i)
    await _patch_profile(c, n, lambda cfg: xray.add_warp(cfg, everything=(mode == "all")))


@router.callback_query(F.data.startswith("wp:rmout:"))
async def warp_rm_out(c: CallbackQuery):
    n = await db.get(db.Node, c.data.split(":")[2])
    await _patch_profile(c, n, xray.remove_warp)

"""«Настройка безопасности»: UFW (правила, IPv6, ping, сброс), SSH (порт, пароль, root), защита панели."""
import re

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from .. import crypto, db, pauth, proxy, scripts, ssh
from ..forms import Field, form, start_form
from ..runner import run_task
from ..ui import chat_id, h, kb, say, show
from .servers import server_label

router = Router(name="security")

UFW_RULE_RE = re.compile(r"^(\d{1,5}(:\d{1,5})?(/(tcp|udp))?|from [0-9a-fA-F.:/]+( to any port \d{1,5}(:\d{1,5})?( proto (tcp|udp))?)?)$")


@router.callback_query(F.data == "sec")
async def sec_menu(c: CallbackQuery):
    servers = await db.all_(db.Server)
    panels = await db.all_(db.Panel)
    rows = [[(await server_label(s), f"sec:s:{s.id}")] for s in servers]
    rows += [[(f"🔒 Защита панели · {p.name}", f"sec:p:{p.id}")] for p in panels]
    rows.append([("⬅️ Назад", "mng")])
    await show(c, "🛡 <b>Безопасность</b>\n\nСервер: UFW, IPv6, ping, SSH-порт, вход по паролю, root.\n"
                  "Панель: защита по docs.rw (Caddy with custom path / TinyAuth), API — X-Api-Key.", kb(*rows))


async def _srv(c: CallbackQuery, idx: int = 2) -> db.Server | None:
    s = await db.get(db.Server, c.data.split(":")[idx])
    if not s:
        await c.answer("Сервер не привязан", show_alert=True)
    return s


@router.callback_query(F.data.startswith("sec:s:"))
async def sec_server(c: CallbackQuery):
    if not (s := await _srv(c)):
        return
    i = s.id
    await show(c, f"🛡 <b>{h(s.name)}</b> · <code>{h(s.host)}:{s.port}</code>\n"
                  f"Бот входит: {'🔑 по ключу' if s.auth == 'key' else '🔒 по паролю'}",
               kb([("🧱 Firewall (UFW)", f"ufw:m:{i}"), ("🔐 SSH", f"ssh:m:{i}")],
                  [("🚀 BBR: включить", f"bbr:{i}:1"), ("выключить", f"bbr:{i}:0"), ("статус", f"bbr:{i}:s")],
                  [("📊 Статус всего", f"sec:st:{i}")],
                  [("⬅️ Безопасность", "sec"), ("🖥 Сервер", f"srv:v:{i}")]))


@router.callback_query(F.data.startswith("bbr:"))
async def bbr_toggle(c: CallbackQuery, bot: Bot):
    _, i, mode = c.data.split(":")
    s = await db.get(db.Server, i)
    script = scripts.BBR_STATUS if mode == "s" else scripts.bbr(mode == "1")
    await c.answer()
    await run_task(bot, c.message.chat.id, s, "BBR " + {"1": "вкл", "0": "выкл", "s": "статус"}[mode], script)


@router.callback_query(F.data.startswith("sec:st:"))
async def sec_status(c: CallbackQuery, bot: Bot):
    if s := await _srv(c):
        await c.answer()
        await run_task(bot, c.message.chat.id, s, "Статус безопасности",
                       scripts.UFW_STATUS + scripts.SSH_STATUS.split("\n", 1)[1] + scripts.BBR_STATUS.split("\n", 1)[1])


# ------------------------------------------------------------------ UFW
@router.callback_query(F.data.startswith("ufw:m:"))
async def ufw_menu(c: CallbackQuery):
    if not (s := await _srv(c)):
        return
    i = s.id
    await show(c, f"🧱 <b>UFW · {h(s.name)}</b>\n\n"
                  "«Включить» ставит deny incoming / allow outgoing, открывает SSH-порт и порты по ролям сервера "
                  "(панель/бот/нода: 80, 443 tcp+udp; нода: 2222 только с IP панели).",
               kb([("✅ Включить (по ролям)", f"ufw:on:{i}"), ("⛔️ Выключить", f"ufw:off:{i}")],
                  [("➕ Открыть порт", f"ufw:allow:{i}"), ("➖ Удалить правило", f"ufw:rules:{i}")],
                  [("🌐 IPv6 в UFW: ВЫКЛ", f"ufw:v6:{i}:0"), ("ВКЛ", f"ufw:v6:{i}:1")],
                  [("🚫 IPv6 в системе: ВЫКЛ", f"sys:v6:{i}:0"), ("ВКЛ", f"sys:v6:{i}:1")],
                  [("🏓 Ping: блокировать", f"ufw:ping:{i}:0"), ("разрешить", f"ufw:ping:{i}:1")],
                  [("📊 Статус", f"ufw:st:{i}"), ("♻️ Сбросить правила", f"ufw:reset:{i}")],
                  [("⬅️ Назад", f"sec:s:{i}")]))


async def _role_rules(s: db.Server) -> list[str]:
    panels = await db.all_(db.Panel, db.Panel.server_id == s.id)
    nodes = await db.all_(db.Node, db.Node.server_id == s.id)
    bots = await db.all_(db.Bedolaga, db.Bedolaga.server_id == s.id)
    rules = []
    if panels or bots or nodes:
        rules += ["80/tcp", "443/tcp", "443/udp"]
    for n in nodes:
        p = await db.get(db.Panel, n.panel_id)
        psrv = await db.get(db.Server, p.server_id) if p else None
        if psrv:
            rules.append(f"from {psrv.host} to any port 2222 proto tcp")
    return list(dict.fromkeys(rules))


@router.callback_query(F.data.startswith("ufw:on:"))
async def ufw_on(c: CallbackQuery, bot: Bot):
    if s := await _srv(c):
        await c.answer()
        await run_task(bot, c.message.chat.id, s, "UFW: включение", scripts.ufw_enable(s.port, await _role_rules(s)))


@router.callback_query(F.data.startswith(("ufw:off:", "ufw:st:")))
async def ufw_simple(c: CallbackQuery, bot: Bot):
    if s := await _srv(c):
        off = c.data.startswith("ufw:off:")
        await c.answer()
        await run_task(bot, c.message.chat.id, s, "UFW выкл" if off else "UFW статус",
                       scripts.UFW_DISABLE if off else scripts.UFW_STATUS)


@router.callback_query(F.data.startswith("ufw:reset:"))
async def ufw_reset(c: CallbackQuery):
    i = c.data.split(":")[2]
    await show(c, "♻️ Сбросить все правила UFW? Он выключится, потом включи заново «по ролям».",
               kb([("♻️ Да, сбросить", f"ufw:resetok:{i}"), ("✖️ Нет", f"ufw:m:{i}")]))


@router.callback_query(F.data.startswith("ufw:resetok:"))
async def ufw_reset_ok(c: CallbackQuery, bot: Bot):
    if s := await _srv(c):
        await c.answer()
        await run_task(bot, c.message.chat.id, s, "UFW: сброс", scripts.UFW_RESET)


@router.callback_query(F.data.startswith(("ufw:v6:", "sys:v6:", "ufw:ping:")))
async def ufw_toggles(c: CallbackQuery, bot: Bot):
    a, b, i, on = c.data.split(":")
    s = await db.get(db.Server, i)
    on = on == "1"
    if (a, b) == ("ufw", "v6"):
        script, title = scripts.ufw_ipv6(on), f"IPv6 в UFW {'ВКЛ' if on else 'ВЫКЛ'}"
    elif a == "sys":
        script, title = scripts.sys_ipv6(on), f"IPv6 в системе {'ВКЛ' if on else 'ВЫКЛ'}"
    else:
        script, title = scripts.ufw_ping(on), f"Ping {'разрешён' if on else 'блок'}"
    await c.answer()
    await run_task(bot, c.message.chat.id, s, title, script)
    if a == "sys" and not on:
        await say(c, "ℹ️ WARP-native проверяет IPv6 при установке — если ставишь WARP, IPv6 в системе не выключай.")


@form("ufw_allow", "➕ Открыть порт в UFW", [
    Field("rule", "Правило, например <code>8080/tcp</code>, <code>2053</code>, <code>10000:10100/udp</code> или "
                  "<code>from 1.2.3.4 to any port 2222 proto tcp</code>:")])
async def ufw_allow_done(event, values, ctx):
    s = await db.get(db.Server, ctx["id"])
    rule = values["rule"].strip()
    if not UFW_RULE_RE.match(rule):
        return await say(event, "❌ Не понял правило.", kb([("🔁 Ещё раз", f"ufw:allow:{s.id}")]))
    await run_task(event.bot, chat_id(event), s, f"UFW allow {rule}", scripts.ufw_allow(rule))


@router.callback_query(F.data.startswith("ufw:allow:"))
async def ufw_allow(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "ufw_allow", ctx={"id": int(c.data.split(":")[2])})


@router.callback_query(F.data.startswith("ufw:rules:"))
async def ufw_rules(c: CallbackQuery):
    if not (s := await _srv(c)):
        return
    await c.answer("Читаю правила…")
    try:
        _code, out = await ssh.run(s, scripts.UFW_RULES, timeout=60)
    except Exception as e:  # noqa: BLE001
        return await say(c, f"❌ {h(e)}")
    rules = re.findall(r"^##VM R(\d+)=(.*)$", out, re.M)
    rows = [[(f"🗑 [{n}] {r.strip()}"[:60], f"ufw:del:{s.id}:{n}")] for n, r in rules] or [[("Правил нет", "noop")]]
    rows.append([("⬅️ UFW", f"ufw:m:{s.id}")])
    warn = f"\n⚠️ Правило SSH-порта {s.port} не удаляй — потеряешь доступ." if rules else ""
    await show(c, f"➖ <b>Удалить правило UFW</b> · {h(s.name)}{warn}", kb(*rows))


@router.callback_query(F.data.startswith("ufw:del:"))
async def ufw_del(c: CallbackQuery, bot: Bot):
    _, _, i, n = c.data.split(":")
    s = await db.get(db.Server, i)
    await c.answer()
    await run_task(bot, c.message.chat.id, s, f"UFW delete [{n}]", scripts.ufw_delete(int(n)))
    await say(c, "Номера правил сдвинулись — открой список заново.", kb([("➖ Ещё удалить", f"ufw:rules:{s.id}")]))


# ------------------------------------------------------------------ SSH
@router.callback_query(F.data.startswith("ssh:m:"))
async def ssh_menu(c: CallbackQuery):
    if not (s := await _srv(c)):
        return
    i = s.id
    await show(c, f"🔐 <b>SSH · {h(s.name)}</b>\nПорт: <code>{s.port}</code> · бот входит "
                  f"{'по ключу 🔑' if s.auth == 'key' else 'по паролю 🔒'}\n\n"
                  "Вход по паролю отключается только если бот уже входит по ключу.\n"
                  "Смена порта безопасная: sshd сначала слушает старый+новый, бот проверяет вход на новом, "
                  "и только потом старый закрывается.",
               kb([("🔢 Сменить SSH-порт", f"ssh:port:{i}"), ("📊 Статус SSH", f"ssh:st:{i}")],
                  [("🔒 Пароль: ВЫКЛ", f"ssh:pw:{i}:0"), ("🔓 Пароль: ВКЛ", f"ssh:pw:{i}:1")],
                  [("👑 root: только по ключу", f"ssh:root:{i}:prohibit-password")],
                  [("👑 root: можно", f"ssh:root:{i}:yes"), ("👑 root: нельзя", f"ssh:root:{i}:no")],
                  [("🔑 Вход бота / ключи", f"srv:auth:{i}")],
                  [("⬅️ Назад", f"sec:s:{i}")]))


@router.callback_query(F.data.startswith("ssh:st:"))
async def ssh_status(c: CallbackQuery, bot: Bot):
    if s := await _srv(c):
        await c.answer()
        await run_task(bot, c.message.chat.id, s, "SSH статус", scripts.SSH_STATUS)


@router.callback_query(F.data.startswith("ssh:pw:"))
async def ssh_password(c: CallbackQuery, bot: Bot):
    _, _, i, on = c.data.split(":")
    s = await db.get(db.Server, i)
    enable = on == "1"
    if not enable:
        if s.auth != "key":
            return await c.answer("Сначала переведи бота на вход по ключу (🔑 Вход бота / ключи)", show_alert=True)
        await c.answer("Проверяю вход по ключу…")
        ok, info = await ssh.check(s, use_password=False)
        if not ok:
            return await say(c, f"❌ Вход по ключу не работает — пароль не отключаю.\n<code>{h(info)}</code>")
    else:
        await c.answer()
    await run_task(bot, c.message.chat.id, s, f"SSH: вход по паролю {'ВКЛ' if enable else 'ВЫКЛ'}",
                   scripts.ssh_password_auth(enable))


@router.callback_query(F.data.startswith("ssh:root:"))
async def ssh_root(c: CallbackQuery, bot: Bot):
    _, _, i, mode = c.data.split(":")
    s = await db.get(db.Server, i)
    if s.username == "root" and mode == "no":
        return await c.answer("Бот входит как root — так ты отрежешь ему доступ.", show_alert=True)
    if s.username == "root" and mode == "prohibit-password" and s.auth != "key":
        return await c.answer("Бот входит под root по паролю — сначала переведи его на ключ.", show_alert=True)
    await c.answer()
    await run_task(bot, c.message.chat.id, s, f"SSH: PermitRootLogin {mode}", scripts.ssh_root_login(mode))


@form("ssh_port", "🔢 Новый SSH-порт", [
    Field("port", "Новый порт (1024–65535, не занятый: не 443, 2222, 8443…):", "int")])
async def ssh_port_done(event, values, ctx):
    s = await db.get(db.Server, ctx["id"])
    new, old = int(values["port"]), s.port
    if not (1024 <= new <= 65535) or new in (2222, 3000, 3010, 8080, 8443, old):
        return await say(event, "❌ Выбери другой порт.", kb([("🔁 Ещё раз", f"ssh:port:{s.id}")]))
    # шаг 1: sshd слушает оба порта
    r1 = await run_task(event.bot, chat_id(event), s, f"SSH: порт {old} + {new}", scripts.ssh_ports([old, new]))
    if not r1.ok:
        return await say(event, "❌ Не получилось, порт не меняю.")
    # шаг 2: бот входит на новом порту
    s.port = new
    ok, info = await ssh.check(s)
    if not ok:
        s.port = old
        await run_task(event.bot, chat_id(event), s, "SSH: откат порта", scripts.ssh_ports([old]))
        return await say(event, f"❌ На порт {new} войти не удалось (<code>{h(info)}</code>). Вернул {old}.\n"
                                "Проверь фаервол у хостера (security group).")
    s = await db.save(s)
    # шаг 3: оставляем только новый
    r3 = await run_task(event.bot, chat_id(event), s, f"SSH: только порт {new}",
                        scripts.ssh_ports([new], close_port=old))
    await say(event, f"{'✅' if r3.ok else '⚠️'} SSH теперь на порту <b>{new}</b>, в боте порт обновлён.\n"
                     f"Себе в ~/.ssh/config: <code>Port {new}</code>", kb([("⬅️ SSH", f"ssh:m:{s.id}")]))


@router.callback_query(F.data.startswith("ssh:port:"))
async def ssh_port(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "ssh_port", ctx={"id": int(c.data.split(":")[2])})


# ------------------------------------------------------------------ защита панели (docs.rw/security)
async def _psrv(p: db.Panel):
    return await db.get(db.Server, p.server_id) if p.server_id else None


@router.callback_query(F.data.startswith("sec:p:"))
async def sec_panel(c: CallbackQuery):
    await _sec_screen(c, await db.get(db.Panel, c.data.split(":")[2]))


async def _sec_screen(event, p: db.Panel):
    from .install import protect_text
    i = p.id
    server = await _psrv(p)
    kind = proxy.kind_of(server)
    cf = pauth.conf(p)
    text = (f"🔒 <b>Защита панели · {h(p.name)}</b>\n"
            f"Прокси: {kind.capitalize()} · по docs.rw: "
            + ("<i>Caddy with custom path</i>" if kind == "caddy" else "<i>TinyAuth for Nginx</i>")
            + "\n\n" + protect_text(p))
    if p.protected:
        text += (f"API: {pauth.API_MODES.get(cf.get('api', 'protected'))}\n"
                 f"X-Api-Key (бот/Bedolaga): <tg-spoiler><code>{h(pauth.xkey(p) or '—')}</code></tg-spoiler>\n")
    else:
        text += ("\nCaddy: вход только по секретному пути <code>https://панель/путь</code> → логин/пароль + MFA, "
                 "без пути — обрыв.\nNginx: каждый запрос проверяет TinyAuth, вход на отдельном домене.\n"
                 "API-ключ для бота и Bedolaga выпускается автоматически.")
    if not p.managed_proxy:
        text += "\n⚠️ Прокси сейчас не от бота — при включении бот заберёт его на себя (бэкап и откат)."
    rows = []
    if not p.protected:
        rows.append([("🔒 Включить защиту", f"sec:pon:{i}", "success")])
    else:
        if kind == "caddy":
            rows.append([(f"🔐 MFA: {'вкл' if cf.get('mfa', True) else 'выкл'}", f"sec:pmfa:{i}"),
                         ("✏️ Путь входа", f"sec:pkey:{i}")])
        else:
            rows.append([("🌐 Домен входа TinyAuth", f"sec:pta:{i}")])
        rows.append([("📡 Режим API", f"sec:papi:{i}"), ("👤 Логин/пароль", f"sec:pcred:{i}")])
        rows.append([("♻️ Новый API-ключ", f"sec:prot:{i}"), ("⛔️ Выключить", f"sec:poff:{i}", "danger")])
    rows.append([(f"🔀 Перейти на {'Nginx' if kind == 'caddy' else 'Caddy'}", f"pn:sw:{i}")])
    rows.append([("⬅️ Назад", "sec"), ("🖥 Панель", f"pn:v:{i}")])
    await show(event, text, kb(*rows))


async def _apply(event, bot: Bot, p: db.Panel, change, reset_portal: bool = False):
    """change(p) меняет защиту в памяти → пересборка прокси сервера; не вышло — ничего не сохраняем."""
    from ..discover import fix_proxy
    from .install import protect_text
    server = await _psrv(p)
    if not server:
        return await say(event, "❌ У панели нет SSH-сервера.", kb([("🖥 Сервер панели", f"pn:srv:{p.id}")]))
    kind = proxy.kind_of(server)
    old = (p.protected, p.cookie_enc, p.auth_enc)
    change(p)
    if p.protected and kind == "nginx" and not pauth.conf(p).get("ta_domain"):
        return await say(event, "Для Nginx нужен домен страницы входа TinyAuth.",
                         kb([("🌐 Указать домен", f"sec:pta:{p.id}")], [("⬅️ Назад", f"sec:p:{p.id}")]))
    if not p.managed_proxy:
        await db.save(p)
        ok = await fix_proxy(bot, chat_id(event), server)
        if not ok:
            p = await db.get(db.Panel, p.id)
            p.protected, p.cookie_enc, p.auth_enc = old
            await db.save(p)
    else:
        res = await proxy.apply(bot, chat_id(event), server, "🔒 Защита панели", override=[p], reset_portal=reset_portal)
        ok = bool(res and res.ok)
    p = await db.get(db.Panel, p.id)
    await say(event, ("✅ Применено.\n\n" + protect_text(p)) if ok
              else "❌ Не применилось — прежние настройки остались (лог выше).",
              kb([("⬅️ Защита панели", f"sec:p:{p.id}")]))


@router.callback_query(F.data.startswith(("sec:pon:", "sec:poff:", "sec:pmfa:", "sec:papi:", "sec:prot:")))
async def sec_panel_toggle(c: CallbackQuery, bot: Bot, state: FSMContext):
    act, pid = c.data.split(":")[1], c.data.split(":")[2]
    p = await db.get(db.Panel, pid)
    server = await _psrv(p)
    kind = proxy.kind_of(server)
    if act == "pon" and kind == "nginx" and not pauth.conf(p).get("ta_domain"):
        return await start_form(c, state, "sec_pta", ctx={"id": p.id, "enable": True})
    await c.answer()

    def change(x: db.Panel):
        cf = pauth.conf(x)
        if act == "pon":
            x.protected = True
            pauth.ensure(x, kind)
        elif act == "poff":
            x.protected = False
        elif act == "pmfa":
            cf["mfa"] = not cf.get("mfa", True)
            pauth.set_conf(x, cf)
        elif act == "papi":
            modes = list(pauth.API_MODES)
            cf["api"] = modes[(modes.index(cf.get("api", "protected")) + 1) % len(modes)]
            pauth.set_conf(x, cf)
        elif act == "prot":
            for k in ("ckey", "ckey_json", "ta_pass", "ta_sig"):
                cf.pop(k, None)
            pauth.set_conf(x, cf)
            pauth.ensure(x, kind)
    await _apply(c, bot, p, change)


@form("sec_pkey", "✏️ Путь входа в панель", [
    Field("key", "Пришли путь входа (будет <code>https://панель/ПУТЬ</code>): 8–64 символа, латиница и цифры. "
                 "Сообщение удалю.", secret=True)])
async def sec_pkey_done(event, values, ctx):
    key = values["key"].strip().strip("/")
    if not re.match(proxy.KEY_RE, key):
        return await say(event, "❌ Путь: 8–64 символа из A-Z a-z 0-9", kb([("🔁 Ещё раз", f"sec:pkey:{ctx['id']}")]))

    def change(x):
        x.cookie_enc = crypto.enc(key)
    await _apply(event, event.bot, await db.get(db.Panel, ctx["id"]), change)


@form("sec_pta", "🌐 Домен входа TinyAuth", [
    Field("domain", "Домен страницы входа, например <code>auth.example.com</code> — тот же корневой домен, "
                    "что у панели, A-запись на сервер панели:", "domain")])
async def sec_pta_done(event, values, ctx):
    p = await db.get(db.Panel, ctx["id"])
    kind = proxy.kind_of(await _psrv(p))

    def change(x):
        if ctx.get("enable"):
            x.protected = True
        pauth.ensure(x, kind, ta_domain=values["domain"])
    await _apply(event, event.bot, p, change)


@router.callback_query(F.data.startswith("sec:pta:"))
async def sec_pta(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "sec_pta", ctx={"id": int(c.data.split(":")[2])})


@form("sec_pcred", "👤 Логин/пароль входа", [
    Field("user", "Логин (латиница/цифры):", "slug"),
    Field("pw", "Пароль (от 12 символов; «-» — сгенерировать). Сообщение удалю:", secret=True),
])
async def sec_pcred_done(event, values, ctx):
    p = await db.get(db.Panel, ctx["id"])
    pw = values["pw"].strip()
    if pw == "-":
        pw = pauth.new_route()
    if len(pw) < 12 or "$" in pw or "\n" in pw or " " in pw:
        return await say(event, "❌ Пароль: от 12 символов, без пробелов и <code>$</code>.",
                         kb([("🔁 Ещё раз", f"sec:pcred:{p.id}")]))
    kind = proxy.kind_of(await _psrv(p))

    def change(x):
        cf = pauth.conf(x)
        cf.update({"user": values["user"], "pass": pw})
        pauth.set_conf(x, cf)
        pauth.ensure(x, kind)
    # caddy-security берёт логин/пароль из .env только при создании базы портала → пересоздаём её (MFA заново)
    await _apply(event, event.bot, p, change, reset_portal=kind == "caddy")


@router.callback_query(F.data.startswith("sec:pcred:"))
async def sec_pcred(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "sec_pcred", ctx={"id": int(c.data.split(":")[2])})


@router.callback_query(F.data.startswith("sec:pkey:"))
async def sec_pkey(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "sec_pkey", ctx={"id": int(c.data.split(":")[2])})


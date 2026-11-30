"""☁️ Cloudflare: аккаунты (API Token или Global API Key), зоны, DNS-записи всех типов:
добавить, изменить, удалить, включить/выключить proxy (оранжевое облако)."""
import functools

import httpx
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from .. import crypto, db
from ..cloudflare import ALL_TYPES, CF, DATA_TYPES, PROXIABLE, CfError, parse_data
from ..forms import Field, form, start_form
from ..ui import Card, h, kb, say, show

router = Router(name="cf")
PER_PAGE = 10
_ZONES: dict[tuple, tuple[str, str]] = {}  # (acc, zid[:12]) → (zid, имя зоны)
_RECS: dict[tuple, str] = {}  # (acc, z12, rid[:12]) → rid
TTL = [("Auto", 1), ("1 мин", 60), ("5 мин", 300), ("30 мин", 1800), ("1 час", 3600), ("1 день", 86400)]


def client(a: db.CfAccount) -> CF:
    return CF(crypto.dec(a.token_enc), a.email)


async def acc(aid) -> db.CfAccount:
    a = await db.get(db.CfAccount, int(aid))
    if not a:
        raise CfError("Аккаунт не найден")
    return a


async def zone_of(a: db.CfAccount, z12: str) -> tuple[str, str]:
    key = (a.id, z12)
    if key not in _ZONES:
        for z in await client(a).all_zones():
            _ZONES[(a.id, z["id"][:12])] = (z["id"], z["name"])
    if key not in _ZONES:
        raise CfError("Зона не найдена")
    return _ZONES[key]


async def rec_of(a: db.CfAccount, z12: str, r12: str) -> tuple[str, str, dict]:
    zid, zname = await zone_of(a, z12)
    rid = _RECS.get((a.id, z12, r12))
    if not rid:
        for r in await client(a).all_records(zid):
            _RECS[(a.id, z12, r["id"][:12])] = r["id"]
        rid = _RECS.get((a.id, z12, r12))
    if not rid:
        raise CfError("Запись не найдена (удалена?)")
    return zid, zname, await client(a).record(zid, rid)


def guard(back=lambda c: "cf"):
    def deco(fn):
        @functools.wraps(fn)
        async def wrap(c: CallbackQuery, *a, **kw):
            try:
                return await fn(c, *a, **kw)
            except (CfError, httpx.HTTPError) as e:
                await show(c, f"❌ <b>Cloudflare</b>: <code>{h(str(e) or type(e).__name__)}</code>", kb([("⬅️ Назад", back(c))]))
        return wrap
    return deco


def _back_acc(c: CallbackQuery) -> str:
    p = c.data.split(":")
    return f"cf:a:{p[2]}:1" if len(p) > 2 and p[2].isdigit() else "cf"


def _back_zone(c: CallbackQuery) -> str:
    p = c.data.split(":")
    return f"cf:z:{p[2]}:{p[3]}:1" if len(p) > 3 else _back_acc(c)


def _short(v: str, n: int = 28) -> str:
    v = v or ""
    return v if len(v) <= n else v[: n - 1] + "…"


def _rel(name: str, zone: str) -> str:
    if name == zone:
        return "@"
    return name[: -len(zone) - 1] if name.endswith("." + zone) else name


def _fqdn(name: str, zone: str) -> str:
    name = (name or "@").strip().rstrip(".")
    if name in ("@", ""):
        return zone
    return name if name == zone or name.endswith("." + zone) else f"{name}.{zone}"


def _content(r: dict) -> str:
    if r.get("type") in DATA_TYPES and r.get("data") and not r.get("content"):
        return " ".join(str(v) for v in r["data"].values())
    return r.get("content") or ""


# ------------------------------------------------------------------ аккаунты
@router.callback_query(F.data == "cf")
async def cf_home(c: CallbackQuery, state: FSMContext):
    await state.clear()
    accs = await db.all_(db.CfAccount)
    rows = [[(f"☁️ {a.name}" + (" · Global Key" if a.email else ""), f"cf:a:{a.id}:1")] for a in accs]
    rows.append([("➕ Добавить аккаунт", "cf:new", "success")])
    rows.append([("⬅️ Меню", "menu")])
    await show(c, f"☁️ <b>Cloudflare</b> ({len(accs)})\n\nDNS-записи всех типов: добавить, изменить, удалить, proxy вкл/выкл.\n"
                  "Нужен <b>API Token</b> с правами <i>Zone → DNS → Edit</i> и <i>Zone → Zone → Read</i> "
                  "(dash.cloudflare.com → My Profile → API Tokens → шаблон «Edit zone DNS») "
                  "или <b>Global API Key</b> + e-mail аккаунта.", kb(*rows))


@router.callback_query(F.data == "cf:new")
async def cf_new(c: CallbackQuery, state: FSMContext):
    await start_form(c, state, "cf_acc")


@form("cf_acc", "➕ Аккаунт Cloudflare", [
    Field("name", "Название (например, основной или имя проекта):"),
    Field("kind", "Чем входим?", "choice", choices=[("🔑 API Token (рекомендую)", "token"), ("🗝 Global API Key + e-mail", "global")]),
    Field("email", "E-mail аккаунта Cloudflare:", when=lambda v: v.get("kind") == "global"),
    Field("token", "Пришли ключ (сообщение удалю):", secret=True),
])
async def cf_acc_done(event, values, ctx):
    email = values.get("email") if values.get("kind") == "global" else None
    token = values["token"].strip()
    try:
        info = await CF(token, email).verify()
        zones = await CF(token, email).all_zones()
    except (CfError, httpx.HTTPError) as e:
        return await say(event, f"❌ Ключ не подошёл: <code>{h(e)}</code>", kb([("🔁 Ещё раз", "cf:new"), ("⬅️ Назад", "cf")]))
    a = await db.save(db.CfAccount(name=values["name"][:100], token_enc=crypto.enc(token), email=email))
    await say(event, f"✅ <b>{h(a.name)}</b>: {h(info)}, зон: {len(zones)}.",
              kb([("🌐 Зоны", f"cf:a:{a.id}:1")], [("⬅️ Cloudflare", "cf")]))


@router.callback_query(F.data.startswith("cf:a:"))
@guard()
async def cf_zones(c: CallbackQuery):
    _, _, aid, page = c.data.split(":")
    a, page = await acc(aid), int(page)
    zones, info = await client(a).zones(page, 20)
    rows = []
    for z in zones:
        _ZONES[(a.id, z["id"][:12])] = (z["id"], z["name"])
        st = "🟢" if z.get("status") == "active" else "🟡"
        rows.append([(f"{st} {z['name']}", f"cf:z:{a.id}:{z['id'][:12]}:1")])
    nav = []
    if page > 1:
        nav.append(("◀️", f"cf:a:{a.id}:{page - 1}"))
    if page < (info.get("total_pages") or 1):
        nav.append(("▶️", f"cf:a:{a.id}:{page + 1}"))
    rows.append(nav)
    rows.append([("✏️ Переименовать", f"cf:ren:{a.id}"), ("🔑 Новый ключ", f"cf:tok:{a.id}")])
    rows.append([("🗑 Удалить аккаунт из бота", f"cf:del:{a.id}", "danger")])
    rows.append([("⬅️ Cloudflare", "cf")])
    await show(c, f"☁️ <b>{h(a.name)}</b> — зоны ({info.get('total_count', len(zones))})\n🟢 активна · 🟡 ожидает NS"
               + ("" if zones else "\n\nЗон не видно — проверь права ключа (Zone → Read)."), kb(*rows))


@router.callback_query(F.data.startswith(("cf:ren:", "cf:tok:")))
async def cf_acc_edit(c: CallbackQuery, state: FSMContext):
    act, aid = c.data.split(":")[1], int(c.data.split(":")[2])
    await start_form(c, state, "cf_ren" if act == "ren" else "cf_tok", ctx={"id": aid})


@form("cf_ren", "✏️ Название", [Field("name", "Новое название:")])
async def cf_ren_done(event, values, ctx):
    a = await acc(ctx["id"])
    a.name = values["name"][:100]
    await db.save(a)
    await say(event, "✅ Переименовал.", kb([("☁️ К аккаунту", f"cf:a:{a.id}:1")]))


@form("cf_tok", "🔑 Новый ключ", [Field("token", "Новый ключ того же типа (сообщение удалю):", secret=True)])
async def cf_tok_done(event, values, ctx):
    a = await acc(ctx["id"])
    try:
        await CF(values["token"].strip(), a.email).verify()
    except (CfError, httpx.HTTPError) as e:
        return await say(event, f"❌ <code>{h(e)}</code>", kb([("⬅️ Назад", f"cf:a:{a.id}:1")]))
    a.token_enc = crypto.enc(values["token"].strip())
    await db.save(a)
    await say(event, "✅ Ключ обновлён.", kb([("☁️ К аккаунту", f"cf:a:{a.id}:1")]))


@router.callback_query(F.data.startswith("cf:del:"))
async def cf_del(c: CallbackQuery):
    a = await acc(c.data.split(":")[2])
    await show(c, f"🗑 Убрать аккаунт <b>{h(a.name)}</b> из бота? В Cloudflare ничего не изменится.",
               kb([("🗑 Убрать", f"cf:del!:{a.id}", "danger"), ("✖️ Нет", f"cf:a:{a.id}:1")]))


@router.callback_query(F.data.startswith("cf:del!:"))
async def cf_del_go(c: CallbackQuery, state: FSMContext):
    await db.delete(await acc(c.data.split(":")[2]))
    await c.answer("Убрал")
    await cf_home(c, state)


# ------------------------------------------------------------------ зона и записи
def _rec_btn(a, z12, zname, r) -> tuple:
    _RECS[(a.id, z12, r["id"][:12])] = r["id"]
    cloud = "🟠" if r.get("proxied") else ("⚪️" if r.get("type") in PROXIABLE else "▫️")
    return (f"{cloud} {r['type']} {_short(_rel(r['name'], zname), 18)} → {_short(_content(r), 22)}",
            f"cf:r:{a.id}:{z12}:{r['id'][:12]}")


@router.callback_query(F.data.startswith("cf:z:"))
@guard(_back_acc)
async def cf_zone(c: CallbackQuery):
    parts = c.data.split(":")
    aid, z12, page = parts[2], parts[3], int(parts[4])
    typ = parts[5] if len(parts) > 5 and parts[5] else None
    a = await acc(aid)
    zid, zname = await zone_of(a, z12)
    recs, info = await client(a).records(zid, page, PER_PAGE, typ)
    rows = [[_rec_btn(a, z12, zname, r)] for r in recs]
    suffix = f":{typ}" if typ else ""
    nav = []
    if page > 1:
        nav.append(("◀️", f"cf:z:{a.id}:{z12}:{page - 1}{suffix}"))
    if page < (info.get("total_pages") or 1):
        nav.append(("▶️", f"cf:z:{a.id}:{z12}:{page + 1}{suffix}"))
    rows.append(nav)
    rows.append([("➕ Добавить запись", f"cf:add:{a.id}:{z12}", "success"),
                 (f"🔎 Тип: {typ or 'все'}", f"cf:zt:{a.id}:{z12}")])
    rows.append([("ℹ️ Зона", f"cf:zi:{a.id}:{z12}"), ("⬅️ Зоны", f"cf:a:{a.id}:1")])
    await show(c, f"🌐 <b>{h(zname)}</b> — записи{(' ' + typ) if typ else ''}: {info.get('total_count', len(recs))}, "
                  f"стр. {page}/{info.get('total_pages') or 1}\n🟠 через Cloudflare · ⚪️ только DNS · ▫️ proxy не бывает",
               kb(*rows))


@router.callback_query(F.data.startswith("cf:zt:"))
async def cf_zone_types(c: CallbackQuery):
    _, _, aid, z12 = c.data.split(":")
    btns = [(t, f"cf:z:{aid}:{z12}:1:{t}") for t in ALL_TYPES]
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    rows.append([("Все типы", f"cf:z:{aid}:{z12}:1")])
    await show(c, "🔎 Показать записи типа:", kb(*rows))


@router.callback_query(F.data.startswith("cf:zi:"))
@guard(_back_zone)
async def cf_zone_info(c: CallbackQuery):
    _, _, aid, z12 = c.data.split(":")
    a = await acc(aid)
    zid, _ = await zone_of(a, z12)
    z = await client(a).zone(zid)
    card = Card(f"🌐 {z['name']}", [
        ("Статус", z.get("status")), ("Тариф", (z.get("plan") or {}).get("name")),
        ("ID зоны", z["id"], "code"),
        ("NS Cloudflare", ", ".join(z.get("name_servers") or [])),
        ("NS у регистратора", ", ".join(z.get("original_name_servers") or []) or "—"),
        ("Пауза", "да" if z.get("paused") else "нет"),
    ])
    await show(c, "", kb([("⬅️ К записям", f"cf:z:{aid}:{z12}:1")]), card=card)


async def _rec_screen(event, a: db.CfAccount, z12: str, r12: str, note: str | None = None):
    zid, zname, r = await rec_of(a, z12, r12)
    rows = [("Тип", r["type"]), ("Имя", r["name"]), ("Значение", _content(r), "code")]
    if r.get("priority") is not None:
        rows.append(("Приоритет", str(r["priority"])))
    if r.get("data"):
        rows += [(f"data.{k}", str(v)) for k, v in r["data"].items()]
    rows += [("TTL", "Auto" if r.get("ttl") == 1 else f"{r.get('ttl')} с"),
             ("Proxy", ("🟠 вкл" if r.get("proxied") else "⚪️ выкл") if r.get("proxiable") else "недоступен для типа"),
             ("Комментарий", r.get("comment") or "—")]
    base = f"{a.id}:{z12}:{r12}"
    btns = []
    if r.get("proxiable"):
        btns.append([("⚪️ Выключить proxy" if r.get("proxied") else "🟠 Включить proxy", f"cf:px:{base}",
                      None if r.get("proxied") else "success")])
    btns.append([("✏️ Значение", f"cf:e:{base}:content"), ("✏️ Имя", f"cf:e:{base}:name")])
    third = [("⏱ TTL", f"cf:e:{base}:ttl"), ("💬 Комментарий", f"cf:e:{base}:comment")]
    btns.append(third)
    if r["type"] in ("MX", "URI"):
        btns.append([("🔢 Приоритет", f"cf:e:{base}:priority")])
    btns.append([("🗑 Удалить", f"cf:rd:{base}", "danger"), ("⬅️ К записям", f"cf:z:{a.id}:{z12}:1")])
    await show(event, "", kb(*btns), card=Card(f"{r['type']} · {_rel(r['name'], zname)}", rows, note=note))


@router.callback_query(F.data.startswith("cf:r:"))
@guard(_back_zone)
async def cf_rec(c: CallbackQuery):
    _, _, aid, z12, r12 = c.data.split(":")
    await _rec_screen(c, await acc(aid), z12, r12)


@router.callback_query(F.data.startswith("cf:px:"))
@guard(_back_zone)
async def cf_proxy(c: CallbackQuery):
    _, _, aid, z12, r12 = c.data.split(":")
    a = await acc(aid)
    zid, _, r = await rec_of(a, z12, r12)
    await client(a).patch(zid, r["id"], {"proxied": not r.get("proxied")})
    await c.answer("🟠 Proxy включён" if not r.get("proxied") else "⚪️ Proxy выключен")
    await _rec_screen(c, a, z12, r12)


@router.callback_query(F.data.startswith("cf:rd:"))
@guard(_back_zone)
async def cf_rec_del(c: CallbackQuery):
    _, _, aid, z12, r12 = c.data.split(":")
    a = await acc(aid)
    _, zname, r = await rec_of(a, z12, r12)
    await show(c, f"🗑 Удалить запись <b>{h(r['type'])} {h(r['name'])}</b> → <code>{h(_short(_content(r), 60))}</code>?\n"
                  "Это нельзя отменить.",
               kb([("🗑 Удалить", f"cf:rd!:{aid}:{z12}:{r12}", "danger"), ("✖️ Нет", f"cf:r:{aid}:{z12}:{r12}")]))


@router.callback_query(F.data.startswith("cf:rd!:"))
@guard(_back_zone)
async def cf_rec_del_go(c: CallbackQuery):
    _, _, aid, z12, r12 = c.data.split(":")
    a = await acc(aid)
    zid, _, r = await rec_of(a, z12, r12)
    await client(a).delete(zid, r["id"])
    _RECS.pop((a.id, z12, r12), None)
    await show(c, f"✅ Запись {h(r['type'])} {h(r['name'])} удалена.", kb([("⬅️ К записям", f"cf:z:{aid}:{z12}:1")]))


# ---- правка поля
EDIT_FIELDS = {
    "content": Field("v", "Новое значение (для SRV: <code>приоритет вес порт цель</code>, CAA: "
                          "<code>0 issue letsencrypt.org</code>, прочие сложные типы — JSON data):", "raw"),
    "name": Field("v", "Новое имя (<code>@</code> — корень зоны, <code>sub</code> или полное имя):"),
    "ttl": Field("v", "TTL:", "choice", choices=TTL),
    "comment": Field("v", "Комментарий (или «-», чтобы убрать):", "raw"),
    "priority": Field("v", "Приоритет (0–65535):", "int"),
}
for _k, _f in EDIT_FIELDS.items():
    def _mk(k=_k, f=_f):
        @form(f"cf_e_{k}", "✏️ Запись DNS", [f])
        async def _done(event, values, ctx):
            a = await acc(ctx["aid"])
            back = kb([("⬅️ К записи", f"cf:r:{a.id}:{ctx['z']}:{ctx['r']}")])
            try:
                zid, zname, r = await rec_of(a, ctx["z"], ctx["r"])
                v = values["v"]
                if k == "content":
                    body = {"data": parse_data(r["type"], v)} if r["type"] in DATA_TYPES else {"content": v.strip()}
                elif k == "name":
                    body = {"name": _fqdn(v, zname)}
                elif k == "comment":
                    body = {"comment": None if v.strip() == "-" else v.strip()[:100]}
                else:
                    body = {k: v}
                await client(a).patch(zid, r["id"], body)
            except (CfError, httpx.HTTPError, ValueError) as e:
                return await say(event, f"❌ <code>{h(e)}</code>", back)
            await _rec_screen(event, a, ctx["z"], ctx["r"], note="✅ Сохранено.")
        return _done
    _mk()


@router.callback_query(F.data.startswith("cf:e:"))
async def cf_edit(c: CallbackQuery, state: FSMContext):
    _, _, aid, z12, r12, k = c.data.split(":")
    await start_form(c, state, f"cf_e_{k}", ctx={"aid": int(aid), "z": z12, "r": r12})


# ---- новая запись
TYPE_CHOICES = [(t, t) for t in ["A", "AAAA", "CNAME", "TXT", "MX", "NS", "SRV", "CAA", "PTR", "HTTPS"]] + [("Другой…", "other")]
CONTENT_HINT = {
    "A": "IPv4, например <code>1.2.3.4</code>", "AAAA": "IPv6, например <code>2001:db8::1</code>",
    "CNAME": "домен-цель, например <code>example.com</code>", "TXT": "текст (SPF, DKIM, проверка домена…)",
    "MX": "почтовый сервер, например <code>mail.example.com</code>", "NS": "NS-сервер, например <code>ns1.example.com</code>",
    "PTR": "домен", "SRV": "<code>приоритет вес порт цель</code>, например <code>10 5 443 srv.example.com</code>",
    "CAA": "<code>флаги тег значение</code>, например <code>0 issue letsencrypt.org</code>",
    "HTTPS": "<code>приоритет цель параметры</code>, например <code>1 . alpn=\"h2,h3\"</code>",
}


def _type(v):
    return (v.get("otype") or "").upper().strip() if v.get("type") == "other" else v.get("type")


@router.callback_query(F.data.startswith("cf:add:"))
async def cf_add(c: CallbackQuery, state: FSMContext):
    _, _, aid, z12 = c.data.split(":")
    await start_form(c, state, "cf_add", ctx={"aid": int(aid), "z": z12})


@form("cf_add", "➕ Новая DNS-запись", [
    Field("type", "Тип записи:", "choice", choices=TYPE_CHOICES),
    Field("otype", "Какой тип? (" + ", ".join(t for t in ALL_TYPES if t not in dict(TYPE_CHOICES)) + ")",
          when=lambda v: v.get("type") == "other"),
    Field("name", "Имя: <code>@</code> — сам домен, <code>sub</code> → sub.домен, <code>*</code> — wildcard, "
                  "для SRV — <code>_service._proto</code>:"),
    Field("content", "Значение: A — IPv4, AAAA — IPv6, CNAME/MX/NS/PTR — домен, TXT — текст, "
                     "SRV — <code>приоритет вес порт цель</code>, CAA — <code>0 issue letsencrypt.org</code>, "
                     "HTTPS/SVCB — <code>приоритет цель параметры</code>, остальное — JSON data:", "raw"),
    Field("priority", "Приоритет MX (меньше — главнее), например <code>10</code>:", "int",
          when=lambda v: _type(v) == "MX"),
    Field("proxied", "Через Cloudflare (оранжевое облако)?", "choice",
          choices=[("🟠 Да, proxy", True), ("⚪️ Нет, только DNS", False)], when=lambda v: _type(v) in PROXIABLE),
    Field("ttl", "TTL:", "choice", choices=TTL),
])
async def cf_add_done(event, values, ctx):
    a = await acc(ctx["aid"])
    back = kb([("🔁 Ещё раз", f"cf:add:{a.id}:{ctx['z']}"), ("⬅️ К записям", f"cf:z:{a.id}:{ctx['z']}:1")])
    t = _type(values)
    if t not in ALL_TYPES:
        return await say(event, f"❌ Тип <code>{h(t)}</code> не поддерживается Cloudflare DNS API.", back)
    try:
        zid, zname = await zone_of(a, ctx["z"])
        body = {"type": t, "name": _fqdn(values["name"], zname), "ttl": values.get("ttl", 1)}
        if t in DATA_TYPES:
            body["data"] = parse_data(t, values["content"])
        else:
            body["content"] = values["content"].strip()
        if t == "MX":
            body["priority"] = values.get("priority", 10)
        if t in PROXIABLE:
            body["proxied"] = bool(values.get("proxied"))
        r = await client(a).create(zid, body)
    except (CfError, httpx.HTTPError, ValueError) as e:
        return await say(event, f"❌ <code>{h(e)}</code>", back)
    _RECS[(a.id, ctx["z"], r["id"][:12])] = r["id"]
    await _rec_screen(event, a, ctx["z"], r["id"][:12], note="✅ Запись создана.")

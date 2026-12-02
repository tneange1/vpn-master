"""Рекламные тексты из реальных тарифов Bedolaga — только факты из бота.

Цены — для нового пользователя: со скидками стартовой промо-группы (в неё попадает человек из рекламы)
по каждому периоду; тарифы, закрытые для этой группы, не берутся. Подача выгодная, но честная:
скидка — в начале, «навсегда» — в пересчёте на месяцы, упор на то, что всё работает.
Модерация Ads: до 160 символов, без «Telegram», «лучший», «№1», без восклицаний."""
import hashlib
import json

BANNED = ("telegram", "телеграм", "лучш", "№1", "номер один", "!")
LIFETIME_DAYS = 3000  # период от ~8 лет — это «навсегда»


def _rub(v: float) -> str:
    v = round(float(v))
    return f"{v:,}".replace(",", " ")


def _ok(t: str) -> bool:
    low = t.lower()
    return len(t) <= 160 and not any(b in low for b in BANNED)


def _period(days: int) -> str:
    if days >= LIFETIME_DAYS:
        return "навсегда"
    if days % 360 == 0 or days % 365 == 0:
        n = days // 360 if days % 360 == 0 else days // 365
        return "год" if n == 1 else f"{n} года" if n < 5 else f"{n} лет"
    if days % 30 == 0:
        n = days // 30
        return "месяц" if n == 1 else f"{n} мес."
    return f"{days} дн."


def plans_of(o: dict) -> list[dict]:
    plans = []
    for t in o.get("tariffs") or []:
        for d, p in (t.get("prices") or {}).items():
            disc = int((t.get("disc") or {}).get(str(d), 0) or 0)
            plans.append({"name": t["name"], "desc": t.get("desc") or "", "days": int(d), "full": float(p),
                          "disc": disc, "price": float(p) * (100 - disc) / 100, "gb": t.get("gb"),
                          "devices": t.get("devices")})
    if not plans:  # классический режим продаж
        for d, p in (o.get("classic") or {}).items():
            disc = int((o.get("classic_disc") or {}).get(str(d), 0) or 0)
            plans.append({"name": "", "desc": "", "days": int(d), "full": float(p), "disc": disc,
                          "price": float(p) * (100 - disc) / 100, "gb": o.get("classic_gb"),
                          "devices": o.get("classic_devices")})
    return plans


def _from(plans: list[dict]) -> float | None:
    """Цена «в месяц»: месячный план, иначе пересчёт самого короткого (без «навсегда»)."""
    pl = [p for p in plans if p["days"] < LIFETIME_DAYS]
    if not pl:
        return None
    month = [p["price"] for p in pl if 28 <= p["days"] <= 31]
    return min(month) if month else min(p["price"] / p["days"] * 30 for p in pl)


def facts(o: dict) -> dict:
    plans = plans_of(o)
    if not plans:
        return {}
    life = [p for p in plans if p["days"] >= LIFETIME_DAYS]
    return {"from": _from(plans), "devices": max(p["devices"] or 1 for p in plans),
            "unlim": any(p["gb"] == 0 for p in plans), "trial": o.get("trial"), "plans": plans,
            "life": min(life, key=lambda p: p["price"]) if life else None,
            "disc": max(plans, key=lambda p: p["disc"]) if any(p["disc"] for p in plans) else None,
            "names": list(dict.fromkeys(p["name"] for p in plans if p["name"]))}


def build(o: dict) -> list[str]:
    f = facts(o)
    if not f:
        return []
    out = []
    m = _rub(f["from"]) if f["from"] else None
    d = f.get("disc")
    if d:  # скидка — в начало
        out.append(f"🔥 −{d['disc']}% на {_period(d['days'])}: VPN за {_rub(d['price'])} ₽ вместо {_rub(d['full'])} ₽. "
                   "Подключение в боте за минуту ✅")
    if m:
        out += [f"📱 VPN от {m} ₽ в месяц — подключение за минуту прямо в боте 🔑",
                f"🎬 YouTube и соцсети без тормозов — VPN от {m} ₽/мес. Ключ приходит сразу после оплаты ⚡️",
                f"🛡 Всё работает стабильно: VPN от {m} ₽ в месяц, тариф и ключ — в одном боте 📲"]
    lf = f.get("life")
    if lf:  # «навсегда» — в пересчёте, чтобы большая цена не пугала
        msg = f"♾ VPN навсегда за {_rub(lf['price'])} ₽ — один раз оплатил и пользуешься годами 🔑"
        if f["from"]:
            months = lf["price"] / f["from"]
            if months >= 2:
                msg = (f"♾ VPN навсегда по цене {round(months)} мес. подписки — {_rub(lf['price'])} ₽ один раз, "
                       "дальше без оплат 🔑")
        out.append(msg)
    if f["devices"] > 1:
        dm = _from([p for p in f["plans"] if (p["devices"] or 1) >= f["devices"]])
        if dm:
            out.append(f"📱💻📺 Один ключ — до {f['devices']} устройств. VPN от {_rub(dm)} ₽/мес, настройка в боте за минуту ✅")
    if f["unlim"]:
        um = _from([p for p in f["plans"] if p["gb"] == 0])
        if um:
            out.append(f"♾ Безлимитный трафик от {_rub(um)} ₽ в месяц. VPN для видео, игр и работы 🎮")
    tr = f.get("trial")
    if tr and tr.get("days"):
        extra = f", {tr['gb']} ГБ" if tr.get("gb") else ""
        tail = f", дальше от {m} ₽ в месяц" if m else ""
        out.append(f"🎁 Пробный период {tr['days']} дн.{extra} — проверьте, что всё работает{tail} ✅")
    for name in f["names"][:3]:  # тарифы по имени — особые («все страны + LTE» и т.п.)
        pl = [x for x in f["plans"] if x["name"] == name]
        p = min(pl, key=lambda x: (x["days"] >= LIFETIME_DAYS, x["days"]))
        gb = "безлимит" if p["gb"] == 0 else (f"{p['gb']} ГБ" if p["gb"] else "")
        dev = f"до {p['devices']} устр." if p.get("devices") else ""
        bits = ", ".join(x for x in (gb, dev) if x)
        price = (f"{_rub(p['price'])} ₽ один раз и навсегда" if p["days"] >= LIFETIME_DAYS
                 else f"{_rub(p['price'])} ₽ за {_period(p['days'])}") + (f" (−{p['disc']}%)" if p["disc"] else "")
        out.append(f"⭐️ «{name}»: {bits + ', ' if bits else ''}{price}. Подключение в боте 📲")
    seen, res = set(), []
    for t in out:
        if _ok(t) and t not in seen:
            seen.add(t)
            res.append(t)
    return res


def signature(o: dict) -> str:
    """Отпечаток цен/скидок/условий — поменялся, значит старые тексты устарели."""
    f = facts(o)
    raw = json.dumps({k: f.get(k) for k in ("from", "devices", "unlim", "trial", "plans")}, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:10]

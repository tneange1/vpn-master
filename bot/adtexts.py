"""Рекламные тексты из реальных тарифов Bedolaga (только факты из бота: цены, устройства, трафик, пробный период).
Модерация Ads: до 160 символов, без «Telegram», «лучший», «№1», без восклицаний."""
import hashlib
import json

BANNED = ("telegram", "телеграм", "лучш", "№1", "номер один", "!")


def _rub(v: float) -> str:
    return f"{v:,.0f}".replace(",", " ") if float(v).is_integer() else f"{v:.2f}".rstrip("0").rstrip(".")


def _ok(t: str) -> bool:
    low = t.lower()
    return len(t) <= 160 and not any(b in low for b in BANNED)


def facts(o: dict) -> dict:
    """Сводка: мин. цена в месяц, макс. устройств, безлимит, пробный период, длинный тариф со скидкой."""
    plans = []
    for t in o.get("tariffs") or []:
        for d, p in (t.get("prices") or {}).items():
            plans.append({"name": t["name"], "days": int(d), "price": float(p), "gb": t.get("gb"),
                          "devices": t.get("devices")})
    if not plans:  # классический режим продаж
        for d, p in (o.get("classic") or {}).items():
            plans.append({"name": "", "days": int(d), "price": float(p), "gb": o.get("classic_gb"),
                          "devices": o.get("classic_devices")})
    if not plans:
        return {}
    month = [p for p in plans if 28 <= p["days"] <= 31]
    per_month = min((p["price"] for p in month), default=None) or min(p["price"] / p["days"] * 30 for p in plans)
    long = max(plans, key=lambda p: p["days"])
    return {
        "from": per_month, "devices": max(p["devices"] or 1 for p in plans),
        "unlim": any(p["gb"] == 0 for p in plans), "trial": o.get("trial"),
        "long": long if long["days"] >= 90 else None, "plans": plans,
        "names": sorted({p["name"] for p in plans if p["name"]}),
    }


def _from(plans: list[dict]) -> float | None:
    """Цена «в месяц» для набора тарифов: месячный план, иначе пересчёт самого короткого."""
    if not plans:
        return None
    month = [p["price"] for p in plans if 28 <= p["days"] <= 31]
    return min(month) if month else min(p["price"] / p["days"] * 30 for p in plans)


def build(o: dict) -> list[str]:
    f = facts(o)
    if not f:
        return []
    m = _rub(f["from"])
    out = [
        f"📱 VPN от {m} ₽ в месяц — подключение за минуту прямо в боте 🔑",
        f"🎬 YouTube и соцсети без тормозов — VPN от {m} ₽/мес. Ключ приходит сразу после оплаты ⚡️",
        f"🛡 Стабильный VPN от {m} ₽ в месяц. Тариф, оплата и ключ — всё в одном боте 📲",
    ]
    if f["devices"] > 1:  # цена — того тарифа, где правда столько устройств
        dm = _from([p for p in f["plans"] if (p["devices"] or 1) >= f["devices"]])
        out.append(f"📱💻📺 Один ключ — до {f['devices']} устройств. VPN от {_rub(round(dm))} ₽/мес, настройка в боте за минуту ✅")
    if f["unlim"]:
        um = _from([p for p in f["plans"] if p["gb"] == 0])
        out.append(f"♾ Безлимитный трафик от {_rub(round(um))} ₽ в месяц. VPN для видео, игр и работы 🎮")
    tr = f.get("trial")
    if tr and tr.get("days"):
        extra = f", {tr['gb']} ГБ" if tr.get("gb") else ""
        out.append(f"🎁 Пробный период {tr['days']} дн.{extra} — проверьте скорость VPN, дальше от {m} ₽ в месяц ✅")
    lg = f.get("long")
    if lg:
        months = round(lg["days"] / 30)
        pm = lg["price"] / months if months else lg["price"]
        if pm < f["from"] * 0.97:
            out.append(f"💳 {_rub(lg['price'])} ₽ за {months} мес. — выходит {_rub(round(pm))} ₽ в месяц. VPN с ключом прямо в боте 🔑")
    for name in f["names"][:2]:
        p = min((x for x in f["plans"] if x["name"] == name), key=lambda x: x["days"])
        gb = "безлимит" if p["gb"] == 0 else (f"{p['gb']} ГБ" if p["gb"] else "")
        dev = f"до {p['devices']} устр." if p.get("devices") else ""
        bits = ", ".join(x for x in (gb, dev) if x)
        out.append(f"⭐️ Тариф «{name}»: {bits + ', ' if bits else ''}{_rub(p['price'])} ₽ за {p['days']} дн. Подключение в боте 📲")
    seen, res = set(), []
    for t in out:
        if _ok(t) and t not in seen:
            seen.add(t)
            res.append(t)
    return res


def signature(o: dict) -> str:
    """Отпечаток цен/условий — поменялся, значит старые тексты устарели."""
    f = facts(o)
    raw = json.dumps({k: f.get(k) for k in ("from", "devices", "unlim", "trial", "plans")}, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:10]

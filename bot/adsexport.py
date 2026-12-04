"""📦 Перенос Telegram Ads в отдельный бот Marketing (github.com/tneange1/Marketing).
Файл ads-export-*.json: профили Ads, правила авто-CPM, подключения Bedolaga (+SSH их серверов), автопилоты,
пресеты, курс TON и ключ Wallet. Секреты — открытым текстом (у Marketing свой ключ шифрования)."""
import json
import time
from datetime import datetime, timezone

from sqlalchemy import select

from . import config, crypto, db

AUTO_FIELDS = ("profile_id", "ad_id", "enabled", "interval_min", "low_views", "high_views", "pct", "step_up",
               "step_down", "min_cpm", "max_cpm", "notify", "last_check", "last_views", "state", "history")
PREFIXES = ("adspilot:", "ads_arabic:", "dest:ads")
KEYS = ("ads_presets", "ton_rub_markup", "ton_rate_last", "wallet_p2p_key")


def _dec(v):
    try:
        return crypto.dec(v) if v else None
    except Exception:  # noqa: BLE001
        return None


async def build() -> tuple[bytes, dict]:
    out = {"format": "vpn-master-ads-export", "version": 1, "created": time.time()}
    out["ads_profiles"] = [{"id": p.id, "name": p.name, "token": _dec(p.token_enc), "account_id": p.account_id}
                           for p in await db.all_(db.AdsProfile)]
    out["ads_auto"] = [{"id": r.id, **{f: getattr(r, f) for f in AUTO_FIELDS}} for r in await db.all_(db.AdsAuto)]
    bds = await db.all_(db.Bedolaga)
    out["bedolaga"] = [{"id": b.id, "name": b.name, "server_id": b.server_id, "hooks_domain": b.hooks_domain,
                        "web_api_token": _dec(b.web_api_token_enc), "bot_token": _dec(b.bot_token_enc),
                        "install_dir": b.install_dir} for b in bds]
    sids = {b.server_id for b in bds if b.server_id}
    servers = [s for s in await db.all_(db.Server) if s.id in sids]
    out["servers"] = [{"id": s.id, "name": s.name, "host": s.host, "port": s.port, "username": s.username,
                       "auth": s.auth, "password": _dec(s.password_enc), "key_id": s.key_id,
                       "host_key": s.host_key, "proxy": s.proxy} for s in servers]
    kids = {s.key_id for s in servers if s.key_id}
    out["ssh_keys"] = [{"id": k.id, "name": k.name, "private": _dec(k.private_enc), "public": k.public}
                       for k in await db.all_(db.SshKey) if k.id in kids]
    st = {}
    async with db.Session() as ses:
        for row in (await ses.scalars(select(db.Setting))).all():
            if row.key in KEYS or row.key.startswith(PREFIXES):
                st[row.key] = row.value
    for sid in sids:  # имена контейнеров бота Bedolaga на его сервере
        v = await db.setting(f"ct:{sid}")
        if v:
            st[f"ct:{sid}"] = v
    if st.get("wallet_p2p_key"):
        st["wallet_p2p_key"] = _dec(st["wallet_p2p_key"])
    out["settings"] = st
    summary = {"profiles": len(out["ads_profiles"]), "bedolaga": len(out["bedolaga"]), "servers": len(servers),
               "pilots": sum(1 for k in st if k.startswith("adspilot:")),
               "presets": len(json.loads(st.get("ads_presets") or "{}"))}
    return json.dumps(out, ensure_ascii=False, indent=1).encode(), summary


async def write() -> tuple:
    data, summary = await build()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    path = config.DATA_DIR / f"ads-export-{ts}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path, summary


async def stop_pilots() -> int:
    """После переноса: автопилоты здесь — на паузу (объявления не трогаем, ими теперь управляет Marketing)."""
    n = 0
    async with db.Session() as ses:
        rows = (await ses.scalars(select(db.Setting).where(db.Setting.key.like("adspilot:%")))).all()
    for row in rows:
        try:
            s = json.loads(row.value or "{}")
        except ValueError:
            continue
        if s.get("on"):
            s["on"] = False
            s.setdefault("log", []).append([time.time(), "📦 Перенесён в Marketing — здесь на паузе"])
            await db.set_setting(row.key, json.dumps(s, ensure_ascii=False))
            n += 1
    return n

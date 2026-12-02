"""Бэкапы панелей Remnawave (отдельно от бэкапа самого бота): создать, хранить, восстановить, автобэкап.
Архивы лежат у бота: data/panel-backups/<id панели>/<YYYYmmdd-HHMMSS>[-auto|-upload].tar.gz (+ .json с описанием)."""
import asyncio
import json
import logging
import re
import time
from pathlib import Path

from aiogram import Bot

from . import config, db, ssh
from .panelscripts import panel_backup, panel_restore

log = logging.getLogger("panelbak")
KEEP_AUTO = 10
REMOTE_IN = "/tmp/vm-panel-restore.tar.gz"
TG_LIMIT = 49 * 1024 * 1024


def folder(pid: int) -> Path:
    d = config.DATA_DIR / "panel-backups" / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    return d


def items(pid: int) -> list[dict]:
    out = []
    for f in sorted(folder(pid).glob("*.tar.gz"), reverse=True):
        meta = {}
        side = f.with_suffix("").with_suffix(".json")
        if side.exists():
            try:
                meta = json.loads(side.read_text())
            except ValueError:
                pass
        out.append({"id": f.name.split(".")[0], "path": f, "size": f.stat().st_size, "mtime": f.stat().st_mtime, **meta})
    return out


def get(pid: int, bid: str) -> dict | None:
    return next((x for x in items(pid) if x["id"] == bid), None)


def remove(pid: int, bid: str) -> None:
    for f in folder(pid).glob(f"{bid}.*"):
        f.unlink(missing_ok=True)


def _save_meta(path: Path, meta: dict) -> None:
    path.with_suffix("").with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False))


async def keep_conf(pid: int) -> dict:
    raw = await db.setting(f"pbak_keep:{pid}")
    try:
        d = json.loads(raw) if raw else {}
    except ValueError:
        d = {}
    return {"keep": int(d.get("keep", KEEP_AUTO)), "days": float(d.get("days", 0)), "manual": bool(d.get("manual"))}


def prune_now(pid: int, pol: dict) -> int:
    """Политика хранения: последние keep и не старше days; ручные — только если pol['manual'].
    Самый свежий бэкап не удаляется. Бэкапы «перед переездом» не трогаем."""
    cand = [x for x in items(pid) if x.get("kind") != "migrate" and (pol.get("manual") or x.get("kind") != "manual")]
    gone = 0
    for i, x in enumerate(cand):
        if i == 0:
            continue
        old = pol.get("days") and time.time() - x["mtime"] > pol["days"] * 86400
        if (pol.get("keep") and i >= pol["keep"]) or old:
            remove(pid, x["id"])
            gone += 1
    return gone


async def _prune(pid: int) -> None:
    prune_now(pid, await keep_conf(pid))


async def create(p: db.Panel, *, bot: Bot | None = None, chat: int | None = None, freeze: bool = False,
                 kind: str = "manual") -> dict:
    """Бэкап с сервера панели → в хранилище бота. С bot/chat — с живым логом, иначе тихо."""
    server = await db.get(db.Server, p.server_id) if p.server_id else None
    if not server:
        raise RuntimeError("панель не привязана к серверу")
    script = panel_backup(freeze)
    if bot and chat:
        from .runner import run_task
        r = await run_task(bot, chat, server, f"Бэкап панели {p.name}", script, timeout=3600)
        ok, marks, out = r.ok, r.marks, r.output
    else:
        code, out = await ssh.run(server, script, timeout=3600)
        marks = dict(line[5:].split("=", 1) for line in out.splitlines() if line.startswith("##VM ") and "=" in line)
        ok = code == 0
    remote = marks.get("PB_FILE")
    if not (ok and remote):
        err = [x[3:] for x in out.splitlines() if x.startswith("!!")]
        raise RuntimeError(err[-1] if err else "бэкап на сервере не получился")
    ts = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    local = folder(p.id) / f"{ts}{'' if kind == 'manual' else '-' + kind}.tar.gz"
    await ssh.download(server, remote, str(local))
    await ssh.run(server, f"rm -f {remote}", timeout=30)
    users, nodes, image = (marks.get("PB_META", "?|?|?").split("|") + ["?", "?", "?"])[:3]
    meta = {"kind": kind, "users": users, "nodes": nodes, "image": image, "server": server.name,
            "host": server.host, "created": time.time()}
    _save_meta(local, meta)
    await _prune(p.id)
    return {"id": local.name.split(".")[0], "path": local, "size": local.stat().st_size, **meta}


async def restore(bot: Bot, chat: int, p: db.Panel, item: dict, server: db.Server):
    """Залить бэкап на server и восстановить панель там. → Result run_task."""
    from .runner import run_task
    await ssh.upload(server, str(item["path"]), REMOTE_IN)
    return await run_task(bot, chat, server, f"Восстановление панели {p.name} на {server.name}",
                          panel_restore(REMOTE_IN), timeout=3600)


def add_uploaded(pid: int, data: bytes, name: str) -> dict:
    """Архив, присланный в Telegram. Проверяем, что это наш бэкап (есть db.pgc и panel.tar.gz)."""
    import io
    import tarfile
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            names = {n.lstrip("./") for n in t.getnames()}
            meta = {}
            if "meta.json" in names:
                m = t.extractfile(next(x for x in t.getmembers() if x.name.lstrip("./") == "meta.json"))
                meta = json.loads(m.read().decode() or "{}") if m else {}
    except (tarfile.TarError, OSError, ValueError, StopIteration) as e:
        raise RuntimeError(f"это не архив бэкапа панели ({e})") from None
    if not {"db.pgc", "panel.tar.gz"} <= names:
        raise RuntimeError("в архиве нет db.pgc и panel.tar.gz — это не бэкап панели от vpn-master")
    ts = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    local = folder(pid) / f"{ts}-upload.tar.gz"
    local.write_bytes(data)
    out = {"kind": "upload", "users": meta.get("users", "?"), "nodes": meta.get("nodes", "?"),
           "image": meta.get("image", "?"), "server": re.sub(r"[^\w.-]", "", name)[:40] or "файл", "created": time.time()}
    _save_meta(local, out)
    return {"id": local.name.split(".")[0], "path": local, "size": len(data), **out}


async def auto_conf(pid: int) -> dict:
    raw = await db.setting(f"pbak:{pid}")
    try:
        return json.loads(raw) if raw else {"hours": 0, "tg": True}
    except ValueError:
        return {"hours": 0, "tg": True}


async def set_auto(pid: int, **kw) -> dict:
    c = await auto_conf(pid)
    c.update(kw)
    await db.set_setting(f"pbak:{pid}", json.dumps(c))
    return c


async def loop(bot: Bot) -> None:
    from . import runtime
    from .ui import h
    await asyncio.sleep(120)
    while True:
        if not (runtime.mode in ("switching", "migrated") or runtime.is_migrated()):
            for p in await db.all_(db.Panel):
                c = await auto_conf(p.id)
                if not c.get("hours") or not p.server_id:
                    continue
                last = max([x["mtime"] for x in items(p.id) if x.get("kind") == "auto"] or [0])
                if time.time() - last < c["hours"] * 3600 - 300:
                    continue
                try:
                    b = await create(p, kind="auto")
                    if c.get("tg", True) and b["size"] <= TG_LIMIT:
                        from . import dest
                        await dest.send_file(bot, "pbak", b["path"], disable_notification=True,
                                             caption=f"🗄 Автобэкап vpn-master · панель <b>{h(p.name)}</b> · пользователей {h(b['users'])}")
                except Exception as e:  # noqa: BLE001
                    log.exception("автобэкап панели %s", p.id)
                    try:
                        await bot.send_message(config.OWNER_ID, f"⚠️ Автобэкап панели {h(p.name)} не сделан: {h(str(e)[:200])}")
                    except Exception:  # noqa: BLE001
                        pass
        await asyncio.sleep(600)

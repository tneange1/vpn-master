"""Link Extractor теперь часть репозитория vpn-master (папка link-extractor/). Бот пакует её в tar.gz,
заливает на сервер по SFTP и собирает там Docker-образ — без GitHub-репозитория экстрактора."""
import hashlib
import io
import tarfile
from pathlib import Path

from . import config

SRC = Path(__file__).resolve().parent.parent / "link-extractor"
REMOTE = "/tmp/vm-link-extractor.tar.gz"
FILES = ("Dockerfile", ".dockerignore", "package.json", "package-lock.json", "src", "public")


def _files() -> list[Path]:
    out = []
    for name in FILES:
        p = SRC / name
        if p.is_dir():
            out += sorted(x for x in p.rglob("*") if x.is_file())
        elif p.exists():
            out.append(p)
    return out


def version() -> str:
    """Версия = хеш содержимого: меняется только когда меняется код экстрактора."""
    h = hashlib.sha256()
    for f in _files():
        h.update(str(f.relative_to(SRC)).encode())
        h.update(f.read_bytes())
    return "vm-" + h.hexdigest()[:8]


def build() -> Path:
    path = config.DATA_DIR / "link-extractor.tar.gz"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for f in _files():
            t.add(f, arcname=str(f.relative_to(SRC)))
    path.write_bytes(buf.getvalue())
    return path


async def push(server) -> str:
    """Залить свежую копию на сервер → версия."""
    from . import ssh
    await ssh.upload(server, str(build()), REMOTE)
    return version()

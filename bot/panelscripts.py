"""Бэкап и переезд панели Remnawave — скрипты для сервера.

В бэкапе всё, что нужно панели: полный дамп её PostgreSQL (пользователи, подписки, сквады, хосты, ноды,
профили, настройки, API-токены, админы) + папка панели (.env с секретами, compose, страница подписки)
+ данные Link Extractor, если он стоит на этом сервере.
"""
from shlex import quote as q

from .scripts import _script

PANEL_ENV = r"""
PC=$(docker ps -a --format '{{.Names}} {{.Image}}' | awk '$2 ~ /remnawave\/backend/ {print $1; exit}')
PC=${PC:-remnawave}
RWD=$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' "$PC" 2>/dev/null || true)
RWD=${RWD:-/opt/remnawave}
parse_db() { # $1 = DATABASE_URL → DBU DBH DBN
  DBU=$(echo "$1" | sed -E 's#^[a-z]+://([^:@]+).*#\1#')
  DBH=$(echo "$1" | sed -E 's#^[^@]+@([^:/]+).*#\1#')
  DBN=$(echo "$1" | sed -E 's#^.*/([^/?]+)(\?.*)?$#\1#')
  [ -n "$DBU" ] && [ -n "$DBH" ] && [ -n "$DBN" ]
}
db_url() { # из .env панели, иначе из окружения контейнера
  local u
  u=$(grep -E '^DATABASE_URL=' "$1/.env" 2>/dev/null | head -1 | cut -d= -f2- | tr -d "\"'")
  [ -n "$u" ] || u=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$PC" 2>/dev/null | grep '^DATABASE_URL=' | head -1 | cut -d= -f2- | tr -d '"')
  echo "$u"
}
"""

BACKUP_BODY = r"""
need_docker
docker ps -a --format '{{.Names}}' | grep -qx "$PC" || { echo "!! панель (remnawave/backend) на сервере не найдена"; exit 2; }
parse_db "$(db_url "$RWD")" || { echo "!! не разобрал DATABASE_URL панели"; exit 2; }
docker ps --format '{{.Names}}' | grep -qx "$DBH" || { echo "!! контейнер базы $DBH не запущен"; exit 2; }
TS=$(date -u +%Y%m%d-%H%M%S)
W=/tmp/vm-panel-backup-$TS; mkdir -p "$W"
if [ "${FREEZE:-0}" = 1 ]; then log "Останавливаю бэкенд панели — после дампа данные не меняются"; docker stop "$PC" >/dev/null 2>&1 || true; fi
log "Дамп базы панели ($DBH / $DBN)"
docker exec "$DBH" pg_dump -U "$DBU" -d "$DBN" -Fc --no-owner > "$W/db.pgc" || { echo "!! pg_dump не удался"; exit 3; }
log "Папка панели $RWD"
tar -czf "$W/panel.tar.gz" -C "$RWD" . || { echo "!! не упаковал $RWD"; exit 3; }
if [ -d /opt/link-extractor/data ]; then
  log "Данные Link Extractor"
  (cd /opt/link-extractor && tar -czf "$W/link-extractor-data.tar.gz" data $( [ -f .env ] && echo .env )) || true
fi
if [ -f /opt/rw-backup-restore/config.env ]; then  # модификация Backup-Restore: её настройки и расписание
  log "Настройки Backup-Restore"
  cp /opt/rw-backup-restore/config.env "$W/rw-backup-restore.env"
  crontab -l 2>/dev/null | grep -F '/opt/rw-backup-restore/backup-restore.sh backup' > "$W/rw-backup-restore.cron" || true
fi
IMG=$(docker inspect -f '{{.Config.Image}}' "$PC" 2>/dev/null || echo "?")
USERS=$(docker exec "$DBH" psql -U "$DBU" -d "$DBN" -tAc 'select count(*) from users' 2>/dev/null || echo "?")
NODES=$(docker exec "$DBH" psql -U "$DBU" -d "$DBN" -tAc 'select count(*) from nodes' 2>/dev/null || echo "?")
printf '{"created":"%s","host":"%s","panel_dir":"%s","image":"%s","users":"%s","nodes":"%s"}\n' \
  "$TS" "$(hostname)" "$RWD" "$IMG" "$USERS" "$NODES" > "$W/meta.json"
OUT=/tmp/vm-panel-backup-$TS.tar.gz
tar -czf "$OUT" -C "$W" . && rm -rf "$W"
log "Бэкап готов: $(du -h "$OUT" | cut -f1), пользователей: $USERS, нод: $NODES"
mark PB_FILE "$OUT"
mark PB_META "$USERS|$NODES|$IMG"
"""


def panel_backup(freeze: bool = False) -> str:
    """Бэкап на сервере панели → /tmp/vm-panel-backup-*.tar.gz (маркер PB_FILE). freeze — остановить
    бэкенд панели перед дампом (для переезда)."""
    return _script(PANEL_ENV + f"FREEZE={1 if freeze else 0}\n" + BACKUP_BODY)


PANEL_UNFREEZE = _script(PANEL_ENV + r"""
docker start "$PC" >/dev/null 2>&1 && log "Бэкенд панели снова запущен" || true
""")

PANEL_STOP = _script(PANEL_ENV + r"""
(cd "$RWD" && docker compose down) && log "Панель на этом сервере остановлена (папка $RWD и тома оставлены)"
[ -d /opt/link-extractor ] && (cd /opt/link-extractor && docker compose down) >/dev/null 2>&1 && log "Link Extractor остановлен" || true
""")

RESTORE_BODY = r"""
need_docker
[ -f "$A" ] || { echo "!! нет архива $A"; exit 2; }
W=$(mktemp -d); tar -xzf "$A" -C "$W" || { echo "!! архив повреждён"; exit 2; }
[ -f "$W/db.pgc" ] && [ -f "$W/panel.tar.gz" ] || { echo "!! в архиве нет db.pgc / panel.tar.gz"; exit 2; }
RWD=$(sed -n 's/.*"panel_dir":"\([^"]*\)".*/\1/p' "$W/meta.json" 2>/dev/null); RWD=${RWD:-/opt/remnawave}
docker network inspect remnawave-network >/dev/null 2>&1 || docker network create remnawave-network >/dev/null
if [ -d "$RWD" ] && [ -n "$(ls -A "$RWD" 2>/dev/null)" ]; then
  BK=/opt/vpn-master-backup/remnawave-$(date +%Y%m%d-%H%M%S); mkdir -p "$BK"
  log "Текущая папка панели → $BK, останавливаю панель"
  (cd "$RWD" && docker compose down) >/dev/null 2>&1 || true
  cp -a "$RWD/." "$BK/" 2>/dev/null || true
fi
mkdir -p "$RWD" && tar -xzf "$W/panel.tar.gz" -C "$RWD"
cd "$RWD"
parse_db "$(db_url "$RWD")" || { echo "!! в .env бэкапа нет DATABASE_URL"; exit 2; }
SVC_DB=$(docker compose config --services 2>/dev/null | grep -xF "$DBH" || true)
[ -n "$SVC_DB" ] || SVC_DB=$(docker compose config --services 2>/dev/null | grep -iE 'db|postgres' | head -1)
log "Скачиваю образы и поднимаю базу ($SVC_DB)"
docker compose pull -q 2>/dev/null || true
docker compose up -d "$SVC_DB"
for i in $(seq 1 60); do docker exec "$DBH" pg_isready -U "$DBU" >/dev/null 2>&1 && break; sleep 2; done
docker exec "$DBH" pg_isready -U "$DBU" >/dev/null 2>&1 || { echo "!! база не поднялась"; exit 3; }
sleep 3
log "Пересоздаю базу $DBN и заливаю дамп"
docker exec "$DBH" psql -U "$DBU" -d template1 -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS \"$DBN\" WITH (FORCE)" -c "CREATE DATABASE \"$DBN\"" >/dev/null \
  || { echo "!! не пересоздал базу"; exit 3; }
if ! docker exec -i "$DBH" pg_restore -U "$DBU" -d "$DBN" --no-owner --role="$DBU" < "$W/db.pgc" 2>/tmp/vm-pg-restore.log; then
  tail -5 /tmp/vm-pg-restore.log; log "pg_restore закончил с предупреждениями (обычно не страшно)"
fi
USERS=$(docker exec "$DBH" psql -U "$DBU" -d "$DBN" -tAc 'select count(*) from users' 2>/dev/null || echo "?")
NODES=$(docker exec "$DBH" psql -U "$DBU" -d "$DBN" -tAc 'select count(*) from nodes' 2>/dev/null || echo "?")
log "В базе: пользователей $USERS, нод $NODES"
docker compose up -d
if [ "${WITH_LE:-1}" = 1 ] && [ -f "$W/link-extractor-data.tar.gz" ]; then
  mkdir -p /opt/link-extractor && tar -xzf "$W/link-extractor-data.tar.gz" -C /opt/link-extractor
  chown -R 1000:1000 /opt/link-extractor/data
  mark LE_DATA 1; log "Данные Link Extractor восстановлены — сам экстрактор поставит бот"
fi
for i in $(seq 1 30); do
  PC=$(docker ps --format '{{.Names}} {{.Image}}' | awk '$2 ~ /remnawave\/backend/ {print $1; exit}')
  [ -n "$PC" ] && break; sleep 2
done
[ -n "$PC" ] || { docker compose ps; echo "!! бэкенд панели не запустился"; exit 4; }
[ -f "$W/rw-backup-restore.env" ] && mark BR_CONF "$(base64 -w0 "$W/rw-backup-restore.env")" && \
  mark BR_CRONL "$(base64 -w0 "$W/rw-backup-restore.cron" 2>/dev/null)"
mark RESTORED "$USERS|$NODES"
rm -rf "$W" "$A"
log "Панель восстановлена и запущена ($PC)"
"""


def panel_restore(archive: str, with_le: bool = True) -> str:
    """Восстановление из архива, уже загруженного на сервер. Папка панели — из бэкапа (те же секреты .env),
    база пересоздаётся и заливается из дампа. Прежняя папка сохраняется в /opt/vpn-master-backup."""
    return _script(PANEL_ENV + f"A={q(archive)}\nWITH_LE={1 if with_le else 0}\n" + RESTORE_BODY)


def node_panel_ip(port: int, new_ip: str, old_ip: str | None) -> str:
    """Нода пускает NODE_PORT только с IP панели — после переезда панели меняем правило UFW."""
    drop = (f"ufw delete allow from {q(old_ip)} to any port {int(port)} proto tcp >/dev/null 2>&1 "
            f"&& log 'UFW: убрал старый IP панели {old_ip}' || true") if old_ip and old_ip != new_ip else "true"
    return _script(f"""
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow from {q(new_ip)} to any port {int(port)} proto tcp >/dev/null && log "UFW: {port}/tcp открыт для панели {new_ip}"
  {drop}
else
  log "UFW не активен — менять нечего"
fi
""")

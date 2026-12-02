"""distillium/remnawave-backup-restore — установка и настройка без терминала.

Скрипт тот же, что в их гите (/opt/rw-backup-restore, команда rw-backup, cron, бэкапы в Telegram),
но config.env, язык и расписание пишет бот — вопросов установщика нет.
Восстановление у них интерактивное — оно открывается во встроенном терминале.
"""
from shlex import quote as q

from .panelscripts import PANEL_ENV
from .scripts import _script

REPO_RAW = "https://raw.githubusercontent.com/distillium/remnawave-backup-restore/main"
DIR = "/opt/rw-backup-restore"

# расписания: ключ → (подпись, cron-время в UTC или спец-значение)
SCHEDULES = {
    "off": ("выкл", ""),
    "1h": ("каждый час", "@hourly"),
    "6h": ("каждые 6 ч", "*/6"),
    "12h": ("2 раза в день (03:00 и 15:00 UTC)", "03:00 15:00"),
    "24h": ("раз в день (03:00 UTC)", "03:00"),
}

DOWNLOAD = rf"""
pkg_need(){{ for b in "$@"; do command -v "$b" >/dev/null 2>&1 || pkg "$b"; done; }}
pkg_need jq gzip tar
command -v crontab >/dev/null 2>&1 || {{ pkg cron; systemctl enable --now cron >/dev/null 2>&1 || true; }}
mkdir -p {DIR}/translations {DIR}/backup {DIR}/logs
chmod 700 {DIR} {DIR}/logs
log "Скачиваю backup-restore.sh и переводы из github.com/distillium/remnawave-backup-restore"
curl -fsSL {REPO_RAW}/backup-restore.sh -o {DIR}/backup-restore.sh.new
head -1 {DIR}/backup-restore.sh.new | grep -q bash || {{ echo "!! скачалось не то"; exit 2; }}
mv {DIR}/backup-restore.sh.new {DIR}/backup-restore.sh && chmod +x {DIR}/backup-restore.sh
for f in ru.sh en.sh; do curl -fsSL {REPO_RAW}/translations/$f -o {DIR}/translations/$f || true; done
ln -sf {DIR}/backup-restore.sh /usr/local/bin/rw-backup
mark BR_VERSION "$(grep -m1 '^VERSION=' {DIR}/backup-restore.sh | cut -d'"' -f2)"
"""


def install(*, token: str, chat: str, thread: str = "", schedule: str = "24h", keep: int = 7,
            fresh: bool = True, panel_dir: str = "", db_user: str = "") -> str:
    """Поставить/перенастроить. fresh=False — только поменять конфиг и cron, не скачивая скрипт."""
    import re
    if not re.fullmatch(r"\d+:[\w-]+", token) or not re.fullmatch(r"-?\d+", chat) or (thread and not thread.isdigit()):
        raise ValueError("токен бота или chat id в неверном формате")
    if schedule.startswith("custom:") and re.fullmatch(r"(\d\d:\d\d ?)+", schedule[7:].strip()):
        times = schedule[7:].strip()
    else:
        times = SCHEDULES.get(schedule, SCHEDULES["24h"])[1]
    over = f"RWD={q(panel_dir)}\n" if panel_dir else ""
    body = PANEL_ENV + over + (DOWNLOAD if fresh else f'[ -x {DIR}/backup-restore.sh ] || {{ echo "!! backup-restore не установлен"; exit 2; }}\n') + rf"""
C={DIR}/config.env
touch "$C"; chmod 600 "$C"
cfg(){{ # ключ значение → KEY="value" (как пишет сам скрипт)
  local k="$1" v="$2" e
  e=$(printf '%s' "$v" | sed -e 's/[\\/&|]/\\&/g')
  if grep -q "^$k=" "$C"; then sed -i "s|^$k=.*|$k=\"$e\"|" "$C"; else printf '%s="%s"\n' "$k" "$v" >> "$C"; fi
}}
parse_db "$(db_url "$RWD")" || DBU=postgres
{{dbu}}
[ "${{DBH:-remnawave-db}}" = remnawave-db ] || log "⚠️ база панели называется $DBH, а backup-restore ждёт контейнер remnawave-db"
cfg BOT_TOKEN {q(token)}
cfg CHAT_ID {q(chat)}
cfg TG_MESSAGE_THREAD_ID {q(thread)}
cfg UPLOAD_METHOD telegram
cfg DB_CONNECTION_TYPE docker
cfg DB_USER "$DBU"
cfg REMNALABS_ROOT_DIR "$RWD"
cfg SKIP_PANEL_BACKUP false
cfg BOT_BACKUP_ENABLED false
cfg RETAIN_BACKUPS_DAYS {int(keep)}
cfg RETAIN_BACKUPS_VALUE {int(keep)}
cfg RETAIN_BACKUPS_UNIT days
cfg LANG_CODE ru
cfg AUTO_UPDATE false
grep -q '^EXTRA_PATHS=' "$C" || cfg EXTRA_PATHS "$( [ -d /opt/link-extractor/data ] && echo /opt/link-extractor/data )"
grep -q '^BACKUP_TIMEOUT_MINUTES=' "$C" || cfg BACKUP_TIMEOUT_MINUTES 60
TIMES={q(times)}
S={DIR}/backup-restore.sh
T=$(mktemp); O=$(mktemp); crontab -l 2>/dev/null | grep -vF "$S backup" > "$O" || true
{{ grep -q '^SHELL=' "$O" || echo 'SHELL=/bin/bash'
  grep -q '^PATH=' "$O" || echo 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin'
  cat "$O"; }} > "$T"; rm -f "$O"
case "$TIMES" in
  "") ;;
  @hourly) echo "@hourly $S backup >> {DIR}/logs/cron.log 2>&1" >> "$T" ;;
  "*/6") echo "0 */6 * * * $S backup >> {DIR}/logs/cron.log 2>&1" >> "$T" ;;
  *) for t in $TIMES; do
       hm=$(date -d "$t UTC" +'%-M %-H')  # время сервера
       echo "$hm * * * $S backup >> {DIR}/logs/cron.log 2>&1" >> "$T"
     done ;;
esac
crontab "$T"; rm -f "$T"
case "$TIMES" in "*/6") cfg CRON_TIMES "каждые 6 ч" ;; *) cfg CRON_TIMES "$TIMES" ;; esac
log "Готово: папка панели $RWD, пользователь БД $DBU, расписание: ${{TIMES:-выкл}}, хранить {int(keep)} дн."
mark BR_OK 1
"""
    return _script(body.replace("{dbu}", f"DBU={q(db_user)}" if db_user else ""))


UPDATE = _script(PANEL_ENV + f'[ -f {DIR}/config.env ] || {{ echo "!! backup-restore не установлен"; exit 2; }}\n' + DOWNLOAD)

BACKUP_NOW = _script(rf"""
[ -x {DIR}/backup-restore.sh ] || {{ echo "!! backup-restore не установлен"; exit 2; }}
log "rw-backup backup — архив придёт в Telegram-бот backup-restore"
{DIR}/backup-restore.sh backup </dev/null 2>&1 | sed -e 's/\x1b\[[0-9;]*[a-zA-Z]//g' | tail -40
ls -1t {DIR}/backup 2>/dev/null | head -1 | sed 's/^/последний: /'
""")

STATUS = _script(rf"""
set +e +o pipefail  # только читаем: пустой grep/ls не должен обрывать скрипт
if [ ! -x {DIR}/backup-restore.sh ]; then mark BR_INSTALLED 0; exit 0; fi
mark BR_INSTALLED 1
mark BR_VERSION "$(grep -m1 '^VERSION=' {DIR}/backup-restore.sh | cut -d'"' -f2)"
mark BR_CRON "$(crontab -l 2>/dev/null | grep -F '{DIR}/backup-restore.sh backup' | awk '{{print $1" "$2" "$3" "$4" "$5}}' | sed 's/ \* \* \*$//;s/@hourly.*/@hourly/' | paste -sd ';' -)"
L=$(ls -1t {DIR}/backup/*.tar.gz* 2>/dev/null | head -1)
[ -n "$L" ] && mark BR_LAST "$(basename "$L")|$(du -h "$L" | cut -f1)|$(date -u -r "$L" +'%d.%m %H:%M UTC')"
mark BR_COUNT "$(ls -1 {DIR}/backup/*.tar.gz* 2>/dev/null | wc -l)"
E=$(tail -n 200 {DIR}/logs/*.log 2>/dev/null | grep -iE 'error|ошибк' | tail -1 | sed -e 's/\x1b\[[0-9;]*[a-zA-Z]//g' | cut -c1-200)
[ -n "$E" ] && mark BR_ERR "$E"
CF=$(ls {DIR}/config.env 2>/dev/null || ls {DIR}/*.env 2>/dev/null | head -1)
if [ -n "$CF" ]; then  # настройки — чтобы подхватить уже установленный backup-restore (читаю как текст, без source)
  cv(){{ grep -E "^(export )?$1=" "$CF" | tail -1 | cut -d= -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"; }}
  mark BR_CFG "$CF"
  mark BR_TOKEN "$(cv BOT_TOKEN)"; mark BR_CHAT "$(cv CHAT_ID)"; mark BR_THREAD "$(cv TG_MESSAGE_THREAD_ID)"
  mark BR_KEEP "$(cv RETAIN_BACKUPS_DAYS)"; mark BR_TIMES "$(cv CRON_TIMES)"; mark BR_UPLOAD "$(cv UPLOAD_METHOD)"
  mark BR_PANEL_DIR "$(cv REMNALABS_ROOT_DIR)"
fi
true
""")

REMOVE = _script(rf"""
T=$(mktemp); crontab -l 2>/dev/null | grep -vF '{DIR}/backup-restore.sh' > "$T" || true; crontab "$T"; rm -f "$T"
rm -f /usr/local/bin/rw-backup
if [ -d {DIR}/backup ] && ls {DIR}/backup/* >/dev/null 2>&1; then
  mkdir -p /opt/vpn-master-backup && mv {DIR}/backup /opt/vpn-master-backup/rw-backup-restore-$(date +%s)
  log "Старые архивы перенесены в /opt/vpn-master-backup"
fi
rm -rf {DIR}
log "backup-restore удалён"
""")

RESTORE_CMD = "rw-backup restore"
MENU_CMD = "rw-backup"


# ------------------------------------------------------------------ переезд их скриптом
def backup_for_move(freeze: bool = True) -> str:
    """rw-backup backup на старом сервере (бэкенд панели остановлен, чтобы после дампа ничего не менялось).
    Путь архива — в ##VM BR_FILE."""
    return _script(PANEL_ENV + rf"""
[ -x {DIR}/backup-restore.sh ] || {{ echo "!! backup-restore не установлен"; exit 2; }}
M=$(mktemp); touch "$M"; sleep 1
if [ {1 if freeze else 0} = 1 ]; then log "Останавливаю бэкенд панели ($PC) на время переезда"; docker stop "$PC" >/dev/null 2>&1 || true; fi
log "rw-backup backup"
{DIR}/backup-restore.sh backup </dev/null 2>&1 | sed -e 's/\x1b\[[0-9;]*[a-zA-Z]//g' | grep -v '^\s*$' | tail -25 || true
F=$(find {DIR}/backup -maxdepth 1 -name 'remnawave_backup_*.tar.gz*' -newer "$M" -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -1 | cut -d' ' -f2-)
rm -f "$M"
[ -n "$F" ] || {{ echo "!! backup-restore не создал архив — смотри лог выше"; exit 3; }}
case "$F" in *.age) echo "!! архив зашифрован (age) — для переезда выключи шифрование в rw-backup"; exit 3;; esac
mark BR_FILE "$F"
mark BR_DIR "$(grep -E '^REMNALABS_ROOT_DIR=' {DIR}/config.env | cut -d= -f2- | tr -d '"')"
mark BR_DBU "$(grep -E '^DB_USER=' {DIR}/config.env | cut -d= -f2- | tr -d '"')"
mark BR_CONF "$(base64 -w0 {DIR}/config.env)"
mark BR_CRONL "$(crontab -l 2>/dev/null | grep -F '{DIR}/backup-restore.sh backup' | base64 -w0)"
log "Архив: $F ($(du -h "$F" | cut -f1))"
""")


# Отвечает на вопросы их интерактивного восстановления (без tty скрипт читает ответы построчно из stdin).
DRIVER = r"""
import os, re, select, subprocess, sys, time
arch = os.path.basename(sys.argv[1])
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
env = dict(os.environ, TERM="xterm")  # с TERM=dumb их `clear` падает и скрипт выходит
p = subprocess.Popen(["/opt/rw-backup-restore/backup-restore.sh", "restore"], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
seg, allout, last, t0 = "", "", time.time(), time.time()
pipe = os.readlink(f"/proc/{p.pid}/fd/0")
def tree(pid):
    out = [pid]
    try:
        for c in open(f"/proc/{pid}/task/{pid}/children").read().split():
            out += tree(int(c))
    except OSError:
        pass
    return out
def waiting():
    # без tty `read -p` не печатает вопрос — поэтому смотрим, ждёт ли кто-то из процессов скрипта ввода с нашего stdin
    for pid in tree(p.pid):
        try:
            sc = open(f"/proc/{pid}/syscall").read().split()
            if sc and sc[0] == "0" and int(sc[1], 16) == 0 and os.readlink(f"/proc/{pid}/fd/0") == pipe:
                return True
        except (OSError, ValueError, IndexError):
            pass
    return False
ctx = ""
def answer(text):
    # вопросы `read -p` без tty не печатаются: решаем по тексту, который скрипт вывел перед ожиданием
    global ctx
    t = text
    if not t.strip() or ("Введите Y" in t and len(t.strip().splitlines()) <= 1):
        t = ctx  # повтор того же вопроса
    ctx = t
    if "Выберите файл для восстановления" in t:
        for m in re.finditer(r"^\s*(\d+)\.\s+(\S+)", t, re.M):
            if m.group(2) == arch:
                return m.group(1)
        return "1"
    rules = [("Выберите источник бэкапа", "1"), ("Восстановить в Docker как есть", "2"),
             ("Всё (БД + файлы)", "1"), ("Восстановить все", "1"),           # меню (печатаются)
             ("В бэкапе найдена панель", "y"), ("завершиться с warning", "y"),  # перед Y/N
             ("бэкап Telegram бота", "n"), ("шифрование выключено", "n")]
    for k, v in rules:
        if k in t:
            return v
    if re.search(r"^\s*0\.\s", t, re.M):
        return "0"   # неизвестное меню — «назад»
    if "Введите Y" in t:
        return "n"
    return ""        # «Нажмите Enter…» и т.п.
while True:
    r, _, _ = select.select([p.stdout], [], [], 0.5)
    if r:
        b = os.read(p.stdout.fileno(), 4096)
        if not b:
            break
        s = ANSI.sub("", b.decode("utf-8", "replace"))
        seg += s; allout += s; last = time.time()
        sys.stdout.write(s); sys.stdout.flush()
        continue
    if p.poll() is not None:
        break
    if time.time() - t0 > 3600:
        p.kill(); print("!! восстановление идёт больше часа — прервал"); sys.exit(4)
    if time.time() - last > 0.8 and waiting():
        a = answer(seg)
        sys.stdout.write(f"  ⟵ {a or '[Enter]'}\n"); sys.stdout.flush()
        try:
            p.stdin.write((a + "\n").encode()); p.stdin.flush()
        except BrokenPipeError:
            break
        seg = ""
p.wait()
ok = "ВОССТАНОВЛЕНИЯ УСПЕШНО ЗАВЕРШ" in allout or "Панель готова" in allout
print("##VM BR_RESTORED=" + ("1" if ok else "0"))
sys.exit(0 if ok else 5)
"""


def restore_moved(archive: str) -> str:
    """На новом сервере: архив уже залит в backup/ их скрипта. Docker + их restore с автоответами."""
    import base64
    drv = base64.b64encode(DRIVER.encode()).decode()
    return _script(rf"""
need_docker
command -v python3 >/dev/null 2>&1 || pkg python3
A={q(archive)}
[ -f "$A" ] || {{ echo "!! нет архива $A"; exit 2; }}
touch "$A"
echo {drv} | base64 -d > /tmp/vm-br-driver.py
log "rw-backup restore — отвечаю на вопросы скрипта сам: источник — локальный файл, этот архив, панель — всё (БД + файлы)"
python3 -u /tmp/vm-br-driver.py "$A"
rc=$?; rm -f /tmp/vm-br-driver.py
[ $rc = 0 ] || exit $rc
PC=$(docker ps --format '{{{{.Names}}}} {{{{.Image}}}}' | awk '$2 ~ /remnawave\/backend/ {{print $1; exit}}')
[ -n "$PC" ] && log "Бэкенд панели запущен: $PC" || {{ echo "!! после восстановления бэкенд панели не запущен"; exit 6; }}
mark RESTORED "?|?"
""")


def prepare_target(conf_b64: str, cron_b64: str) -> str:
    """Новый сервер: их скрипт + config.env со старого как есть + те же строки cron."""
    return _script(DOWNLOAD + rf"""
echo {q(conf_b64)} | base64 -d > {DIR}/config.env; chmod 600 {DIR}/config.env
log "config.env перенесён со старого сервера (тот же бот, чат, расписание, способ отправки)"
L=$(echo {q(cron_b64)} | base64 -d 2>/dev/null)
T=$(mktemp); O=$(mktemp); crontab -l 2>/dev/null | grep -vF "{DIR}/backup-restore.sh backup" > "$O" || true
{{ grep -q '^SHELL=' "$O" || echo 'SHELL=/bin/bash'
  grep -q '^PATH=' "$O" || echo 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin'
  cat "$O"; [ -n "$L" ] && printf '%s\n' "$L"; }} > "$T"; crontab "$T"; rm -f "$T" "$O"
[ -n "$L" ] && log "cron перенесён" || log "на старом сервере cron был выключен — оставил выключенным"
""")

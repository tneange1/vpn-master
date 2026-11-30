"""Reverse proxy: одно описание сайтов → Caddyfile или конфиг Nginx. Всё лежит в /opt/remnawave/caddy
или /opt/remnawave/nginx (один Caddyfile / conf.d + docker-compose.yml + .env).

Защита панели — строго по docs.rw/security (см. pauth.py):
  • Caddy: «Caddy with custom path» — remnawave/caddy-with-auth, вход https://панель/<путь>,
    логин/пароль портала + MFA, API — X-Api-Key (API-ключ портала);
  • Nginx: «TinyAuth for Nginx» — auth_request в TinyAuth на своём домене входа,
    API — X-Api-Key: Basic base64(логин:пароль).
Link Extractor: домен подписки → экстрактор. Если le_on_panel — HTML панели идёт через экстрактор (пункт меню)
и /link-extractor/ открывается на домене панели — за той же защитой.
"""
import re
from dataclasses import dataclass, field
from shlex import quote as q

from . import db, pauth, scripts

KINDS = {"caddy": "Caddy (сертификаты сам)", "nginx": "Nginx + certbot"}
KEY_RE = r"^[A-Za-z0-9]{8,64}$"  # путь входа Caddy
CADDY_IMAGE = "remnawave/caddy-with-auth:latest"
TINYAUTH_IMAGE = "ghcr.io/maposia/remnawave-tinyauth:v5"
TINYAUTH_UP = "tinyauth:3002"


@dataclass
class Route:
    prefix: str  # "/api/" (префикс) или точный путь при exact=True
    upstream: str  # "host:port" (внутри docker-сети) или "https://host"
    strip: bool = False
    exact: bool = False
    public: bool = False  # мимо авторизации (API-режимы «sub»/«open»)


@dataclass
class Site:
    domain: str
    upstream: str
    routes: list = field(default_factory=list)
    auth: dict | None = None  # {"id", "route", "mfa", "api", "ta_domain"}
    html_upstream: str | None = None  # Accept: text/html → сюда (экстрактор для меню панели)


def _https(up: str) -> str | None:
    return up[len("https://"):] if up.startswith("https://") else None


def _all(groups) -> list[Site]:
    return [s for _, ss in groups for s in ss]


# ------------------------------------------------------------------ Caddy
def _cp(up: str, matcher: str = "", ind: str = "\t\t") -> str:
    m = f" {matcher}" if matcher else ""
    host = _https(up)
    if host:
        return f"reverse_proxy{m} {up} {{\n{ind}\theader_up Host {host}\n{ind}}}"
    return f"reverse_proxy{m} http://{up}"


def _caddy_routes(s: Site, ind: str, public: bool) -> list[str]:
    out = []
    for r in s.routes:
        if r.public != public:
            continue
        m = r.prefix if r.exact else r.prefix.rstrip("/") + "/*"
        if r.strip:
            out.append(f"route {m} {{\n{ind}\turi strip_prefix {r.prefix.rstrip('/')}\n{ind}\t{_cp(r.upstream, ind=ind + chr(9))}\n{ind}}}")
        else:
            out.append(f"route {m} {{\n{ind}\t{_cp(r.upstream, ind=ind + chr(9))}\n{ind}}}")
    return out


def _caddy_global(sites: list[Site]) -> str:
    auths = [s for s in sites if s.auth]
    g = ["{"]
    if auths:
        g += ["\torder authenticate before respond", "\torder authorize before respond", ""]
    g += ["\tservers {", "\t\ttrusted_proxies static private_ranges", "\t}"]
    if auths:
        g += ["", "\tsecurity {", "\t\tlocal identity store localdb {", "\t\t\trealm local",
              f"\t\t\tpath {pauth.CADDY_USERS}", "\t\t}"]
        for s in auths:
            a, n, r = s.auth, s.auth["id"], s.auth["route"]
            g += ["", f"\t\tauthentication portal remnawaveportal{n} {{",
                  "\t\t\tcrypto default token lifetime {$AUTH_TOKEN_LIFETIME}",
                  "\t\t\tenable identity store localdb",
                  f"\t\t\tcookie domain {s.domain}",
                  "\t\t\tui {", "\t\t\t\tlinks {",
                  '\t\t\t\t\t"Remnawave" "/dashboard/home" icon "las la-tachometer-alt"',
                  f'\t\t\t\t\t"My Identity" "/{r}/whoami" icon "las la-user"',
                  f'\t\t\t\t\t"API Keys" "/{r}/settings/apikeys" icon "las la-key"',
                  f'\t\t\t\t\t"MFA" "/{r}/settings/mfa" icon "lab la-keycdn"',
                  "\t\t\t\t}", "\t\t\t}",
                  "\t\t\ttransform user {", "\t\t\t\tmatch origin local"]
            if a.get("mfa", True):
                g.append("\t\t\t\trequire mfa")
            g += ["\t\t\t\taction add role authp/admin", "\t\t\t}", "\t\t}", "",
                  f"\t\tauthorization policy panelpolicy{n} {{",
                  "\t\t\tset auth url /restricted",
                  "\t\t\tallow roles authp/admin",
                  f"\t\t\twith api key auth portal remnawaveportal{n} realm local",
                  "\t\t\tacl rule {", '\t\t\t\tcomment "Accept"', "\t\t\t\tmatch role authp/admin",
                  "\t\t\t\tallow stop log info", "\t\t\t}",
                  "\t\t\tacl rule {", '\t\t\t\tcomment "Deny"', "\t\t\t\tmatch any", "\t\t\t\tdeny log warn", "\t\t\t}",
                  "\t\t}"]
        g.append("\t}")
    g.append("}")
    return "\n".join(g)


def _caddy_site(s: Site) -> str:
    t = "\t"
    body = []
    if s.auth:
        n, r, api = s.auth["id"], s.auth["route"], s.auth.get("api", "protected")
        body += [f"@login_path {{\n{t}{t}path /{r} /{r}/ /{r}/auth\n{t}}}",
                 f"handle @login_path {{\n{t}{t}rewrite * /auth\n{t}{t}request_header +X-Forwarded-Prefix /{r}\n"
                 f"{t}{t}authenticate with remnawaveportal{n}\n{t}}}",
                 f"handle_path /restricted* {{\n{t}{t}abort\n{t}}}"]
        body += _caddy_routes(s, t, public=True)
        if api == "sub":
            body.append(f"route /api/sub* {{\n{t}{t}{_cp(s.upstream)}\n{t}}}")
        trusted = s.auth.get("trusted") or []
        tr = (f"{t}{t}@vmtrusted remote_ip {' '.join(trusted)}\n{t}{t}{_cp(s.upstream, '@vmtrusted')}\n"
              if trusted and api != "open" else "")
        body.append("route /api/* {\n" + tr + ("" if api == "open" else f"{t}{t}authorize with panelpolicy{n}\n")
                    + f"{t}{t}{_cp(s.upstream)}\n{t}}}")
        body.append(f"route /{r}* {{\n{t}{t}authenticate with remnawaveportal{n}\n{t}}}")
        inner = [f"authorize with panelpolicy{n}"]
        inner += _caddy_routes(s, t + t, public=False)
        if s.html_upstream:
            inner += ["@vmhtml header Accept *text/html*", _cp(s.html_upstream, "@vmhtml", t + t)]
        inner.append(_cp(s.upstream, ind=t + t))
        body.append("route /* {\n" + "".join(f"{t}{t}{x}\n" for x in inner) + f"{t}}}")
    else:
        inner = _caddy_routes(s, t + t, public=True) + _caddy_routes(s, t + t, public=False)
        if s.html_upstream:
            inner += ["@vmhtml header Accept *text/html*", _cp(s.html_upstream, "@vmhtml", t + t)]
        inner.append(_cp(s.upstream, ind=t + t))
        body.append("route {\n" + "".join(f"{t}{t}{x}\n" for x in inner) + f"{t}}}")
    return f"https://{s.domain} {{\n\tencode gzip zstd\n" + "".join(f"\t{x}\n" for x in body) + "}\n"


def render_caddyfile(groups: list[tuple[str, list[Site]]]) -> str:
    out = ["# vpn-master: весь Caddy в одном файле (docs.rw/security/caddy-with-custom-path)",
           _caddy_global(_all(groups)), ""]
    for name, ss in groups:
        out.append(f"# ---- {name}")
        out += [_caddy_site(s) for s in ss]
    return "\n".join(out)


def caddy_compose() -> str:
    return f"""services:
  caddy:
    image: {CADDY_IMAGE}
    container_name: caddy
    hostname: caddy
    restart: always
    env_file: .env
    ports:
      - "0.0.0.0:80:80"
      - "0.0.0.0:443:443"
      - "0.0.0.0:443:443/udp"
    networks:
      - remnawave-network
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile
      - caddy-data:/data
      - caddy-config:/config
networks:
  remnawave-network:
    name: remnawave-network
    external: true
volumes:
  caddy-data:
  caddy-config:
"""


# ------------------------------------------------------------------ Nginx
def _ident(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)


TA_AUTH = ("        auth_request /tinyauth;\n"
           "        auth_request_set $tinyauth_location $upstream_http_x_tinyauth_location;\n"
           "        error_page 401 403 =302 $tinyauth_location;\n")
TA_LOCATION = ("    location = /tinyauth {\n"
               "        internal;\n"
               f"        set $vm_ta http://{TINYAUTH_UP};\n"
               "        proxy_pass $vm_ta/api/auth/nginx;\n"
               "        proxy_pass_request_body off;\n"
               '        proxy_set_header Content-Length "";\n'
               "        proxy_set_header X-Forwarded-Proto $scheme;\n"
               "        proxy_set_header X-Forwarded-Host $host;\n"
               "        proxy_set_header X-Forwarded-Uri $request_uri;\n"
               "        proxy_set_header X-Api-Key $http_x_api_key;\n"
               "        proxy_set_header Authorization $http_authorization;\n"
               "    }\n")


def _nginx_location(path: str, up: str, strip: bool, auth: bool, html_up: str | None = None,
                    exact: bool = False, allow: list | None = None) -> str:
    host = _https(up)
    target = up if host else f"http://{up}"
    rewrite = f"        rewrite ^{re.escape(path)}(.*)$ /$1 break;\n" if strip else ""
    html = f'        if ($http_accept ~* "text/html") {{ set $vm_up http://{html_up}; }}\n' if html_up else ""
    host_hdr = host if host else "$host"
    ssl = "        proxy_ssl_server_name on;\n" if host else ""
    hide = '        proxy_set_header X-Api-Key "";\n' if auth else ""
    acl = ("        satisfy any;\n" + "".join(f"        allow {ip};\n" for ip in allow) + "        deny all;\n") if allow else ""
    return (f"    location {'= ' if exact else ''}{path} {{\n{acl}{TA_AUTH if auth else ''}"
            f"        set $vm_up {target};\n{html}{rewrite}"
            f"        proxy_pass $vm_up;\n{ssl}"
            "        proxy_http_version 1.1;\n"
            f"        proxy_set_header Host {host_hdr};\n"
            "        proxy_set_header X-Real-IP $remote_addr;\n"
            "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
            "        proxy_set_header X-Forwarded-Proto $scheme;\n"
            "        proxy_set_header X-Forwarded-Host $host;\n"
            "        proxy_set_header X-Forwarded-Port $server_port;\n"
            "        proxy_set_header Authorization $http_authorization;\n"
            f"{hide}"
            "        proxy_set_header Upgrade $http_upgrade;\n"
            "        proxy_set_header Connection $vm_conn;\n"
            "        proxy_send_timeout 60s;\n"
            "        proxy_read_timeout 60s;\n"
            "    }\n")


def render_nginx(cert_name: str, sites: list[Site]) -> str:
    out = []
    for s in sites:
        auth = bool(s.auth)
        locs = TA_LOCATION if auth else ""
        api = (s.auth or {}).get("api", "protected")
        if auth and api == "sub":
            locs += _nginx_location("/api/sub/", s.upstream, False, False)
        if auth and api == "open":
            locs += _nginx_location("/api/", s.upstream, False, False)
        elif auth and (s.auth or {}).get("trusted"):
            locs += _nginx_location("/api/", s.upstream, False, True, allow=s.auth["trusted"])
        locs += "".join(_nginx_location(r.prefix, r.upstream, r.strip, auth and not r.public, exact=r.exact)
                        for r in s.routes)
        locs += _nginx_location("/", s.upstream, False, auth, html_up=s.html_upstream)
        out.append("server {\n"
                   "    listen 443 ssl;\n    http2 on;\n"
                   f"    server_name {s.domain};\n"
                   f"    ssl_certificate /etc/letsencrypt/live/{cert_name}/fullchain.pem;\n"
                   f"    ssl_certificate_key /etc/letsencrypt/live/{cert_name}/privkey.pem;\n"
                   "    ssl_protocols TLSv1.2 TLSv1.3;\n"
                   "    server_tokens off;\n"
                   "    client_max_body_size 50m;\n"
                   "    resolver 127.0.0.11 valid=30s ipv6=off;\n"
                   f"{locs}}}\n")
    return "\n".join(out)


NGINX_DEFAULT = r"""map $http_upgrade $vm_conn { default upgrade; '' close; }
server {
    listen 80 default_server;
    server_name _;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}
server {
    listen 443 ssl default_server;
    server_name _;
    ssl_reject_handshake on;
}
"""


def nginx_compose(ta_domain: str | None) -> str:
    ta = f"""  tinyauth:
    container_name: tinyauth
    hostname: tinyauth
    image: {TINYAUTH_IMAGE}
    restart: unless-stopped
    networks:
      - remnawave-network
    environment:
      - TINYAUTH_SERVER_PORT=3002
      - TINYAUTH_APPURL=https://{ta_domain}
      - TINYAUTH_AUTH_USERSFILE=/data/users.txt
      - TINYAUTH_AUTH_SECURECOOKIE=true
      - TINYAUTH_DATABASE_PATH=/data/tinyauth.db
    volumes:
      - ./tinyauth:/data
""" if ta_domain else ""
    return f"""services:
  nginx:
    image: nginx:stable-alpine
    container_name: nginx
    hostname: nginx
    restart: always
    ports:
      - "0.0.0.0:80:80"
      - "0.0.0.0:443:443"
    networks:
      - remnawave-network
    volumes:
      - ./conf.d:/etc/nginx/conf.d:ro
      - {scripts.CERTBOT_DIR}/certs:/etc/letsencrypt:ro
      - {scripts.CERTBOT_DIR}/www:/var/www/certbot:ro
{ta}networks:
  remnawave-network:
    name: remnawave-network
    external: true
"""


# ------------------------------------------------------------------ сборка скриптов
def _hd(path: str, content: str) -> str:
    return f"cat > {path} <<'VMEOF'\n{content.rstrip()}\nVMEOF\n"


def _caddy_rebuild(groups, env: dict, keys: list[tuple[str, dict]], reset: bool = False) -> str:
    import json
    d = scripts.CADDY_DIR
    envtxt = "".join(f"{k}={v}\n" for k, v in env.items())
    inject = ""
    if keys:
        reset_sh = (f'log "Сбрасываю пользователей портала (новый логин/пароль, MFA заново)"\n'
                    f'docker exec caddy rm -f {pauth.CADDY_USERS}; docker restart caddy >/dev/null; sleep 3\n') if reset else ""
        inject = reset_sh + f"""
command -v jq >/dev/null 2>&1 || pkg jq
U={pauth.CADDY_USERS}
for i in $(seq 1 30); do docker exec caddy test -f "$U" && break; sleep 2; done
docker exec caddy test -f "$U" || {{ echo "!! users.json портала не появился"; exit 6; }}
VM_RESTART=0
"""
        for user, k in keys:
            inject += f"""if ! docker exec caddy grep -q {q(k['prefix'])} "$U"; then
  docker cp caddy:"$U" /tmp/vm_users.json
  jq --arg u {q(user)} --argjson k {q(json.dumps(k))} \\
    '([.users[]?.username] | index($u)) as $i | ($i // 0) as $j | .users[$j].api_keys = (((.users[$j].api_keys // []) | map(select(.comment != "VPNMASTER"))) + [$k]) | .revision = ((.revision // 0) + 1)' \\
    /tmp/vm_users.json > /tmp/vm_users.new && docker cp /tmp/vm_users.new caddy:"$U" && VM_RESTART=1
  rm -f /tmp/vm_users.json /tmp/vm_users.new
  log "API-ключ для бота добавлен в портал (пользователь {user})"
fi
"""
        inject += 'if [ "$VM_RESTART" = 1 ]; then docker restart caddy >/dev/null; sleep 3; fi\n'
    return f"""
need_docker
if running caddy && ! caddy_ours; then echo "!! Работает чужой Caddy — сначала 🩹 Фикс reverse proxy"; exit 3; fi
if running nginx && nginx_ours; then echo "!! Здесь Nginx от vpn-master — переключись через «🔀 Caddy ⇄ Nginx»"; exit 5; fi
if [ -d {d} ] && ! caddy_ours; then move_foreign {d}; fi
mkdir -p {d} && cd {d} && touch .vpn-master
docker network inspect remnawave-network >/dev/null 2>&1 || docker network create remnawave-network >/dev/null
BK=/opt/vpn-master-backup/caddy-$(date +%Y%m%d-%H%M%S); mkdir -p "$BK"; cp -a {d}/. "$BK/"
{_hd("Caddyfile.vm-new", render_caddyfile(groups))}{_hd(".env.vm-new", envtxt)}{_hd("docker-compose.yml.vm-new", caddy_compose())}
log "Проверяю конфиг ({CADDY_IMAGE})"
docker pull -q {CADDY_IMAGE} >/dev/null 2>&1 || true
if ! docker run --rm --env-file .env.vm-new -v "$PWD/Caddyfile.vm-new:/etc/caddy/Caddyfile:ro" {CADDY_IMAGE} \\
     caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/tmp/vm_validate 2>&1; then
  tail -n 15 /tmp/vm_validate; echo "!! Новый Caddyfile не прошёл проверку — оставляю прежний"
  rm -f Caddyfile.vm-new .env.vm-new docker-compose.yml.vm-new; exit 1
fi
cat Caddyfile.vm-new > Caddyfile; mv .env.vm-new .env; chmod 600 .env; mv docker-compose.yml.vm-new docker-compose.yml
rm -f Caddyfile.vm-new; rm -rf sites
docker compose up -d --remove-orphans
sleep 3
if ! running caddy; then
  docker logs --tail 30 caddy 2>&1 || true
  echo "!! Caddy не запустился — возвращаю прежний конфиг"
  cp -a "$BK/." {d}/; docker compose up -d --remove-orphans || true; exit 1
fi
docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || docker restart caddy >/dev/null
caddy_networks
{inject}log "Caddy пересобран: {", ".join(n for n, _ in groups) or "—"} (бэкап $BK)"
"""


def _nginx_rebuild(groups, ta: tuple[str, str] | None, email: str | None) -> str:
    d = scripts.NGINX_DIR
    ta_domain = ta[0] if ta else None
    certs = "".join(f"nginx_cert {q(n)} {q(' '.join(x.domain for x in ss))} || vm_cert_fail\n" for n, ss in groups)
    files = "".join(_hd(f"conf.d/{n}.conf", render_nginx(n, ss)) for n, ss in groups)
    users = ""
    if ta:
        users = (f"mkdir -p tinyauth\n{_hd('tinyauth/users.txt.vm-new', ta[1])}"
                 "if ! cmp -s tinyauth/users.txt.vm-new tinyauth/users.txt; then mv tinyauth/users.txt.vm-new tinyauth/users.txt; VM_TA=1;"
                 " else rm -f tinyauth/users.txt.vm-new; fi\nchmod 600 tinyauth/users.txt\n")
    return f"""
need_docker
if running nginx && ! nginx_ours; then echo "!! Работает чужой Nginx — сначала 🩹 Фикс reverse proxy"; exit 3; fi
if running caddy && caddy_ours; then echo "!! Здесь Caddy от vpn-master — переключись через «🔀 Caddy ⇄ Nginx»"; exit 5; fi
if [ -d {d} ] && ! nginx_ours; then move_foreign {d}; fi
mkdir -p {d}/conf.d && cd {d} && touch .vpn-master
certbot_compose
docker network inspect remnawave-network >/dev/null 2>&1 || docker network create remnawave-network >/dev/null
BK=/opt/vpn-master-backup/nginx-$(date +%Y%m%d-%H%M%S); mkdir -p "$BK"; cp -a {d}/. "$BK/"
{f"export VM_EMAIL={q(email)}" if email else ""}
VM_TA=0
{_hd("conf.d/00-default.conf", NGINX_DEFAULT)}{_hd("docker-compose.yml", nginx_compose(ta_domain))}{users}
docker compose up -d --remove-orphans
sleep 2
if ! running nginx; then  # старые сайты без сертификатов не дают стартовать — сначала только default
  find conf.d -maxdepth 1 -name '*.conf' ! -name 00-default.conf -delete
  docker compose up -d --remove-orphans; sleep 2
fi
running nginx || {{ docker logs --tail 30 nginx 2>&1; echo "!! Nginx не запустился"; cp -a "$BK/." {d}/; docker compose up -d || true; exit 1; }}
[ "$VM_TA" = 1 ] && docker compose restart tinyauth >/dev/null 2>&1 || true
proxy_networks nginx
vm_cert_fail(){{ cp -a "$BK/conf.d/." conf.d/; docker exec nginx nginx -s reload || true; exit 4; }}
{certs}find conf.d -maxdepth 1 -name '*.conf' ! -name 00-default.conf -delete
{files}if docker exec nginx nginx -t; then
  docker exec nginx nginx -s reload
else
  echo "!! Новый конфиг Nginx не прошёл проверку — возвращаю прежний"
  rm -rf conf.d; cp -a "$BK/conf.d" conf.d; docker exec nginx nginx -s reload || true; exit 1
fi
cat > /etc/cron.d/vpn-master-nginx-certs <<'VMEOF'
0 3 * * 1 root cd {scripts.CERTBOT_DIR} && docker compose run --rm -T certbot renew --webroot -w /var/www/certbot >> /var/log/vpn-master-certbot.log 2>&1 && docker exec nginx nginx -s reload
VMEOF
chmod 644 /etc/cron.d/vpn-master-nginx-certs
log "Nginx пересобран: {", ".join(n for n, _ in groups) or "—"} (бэкап $BK)"
"""


@dataclass
class Plan:
    kind: str
    groups: list
    panels: list  # db.Panel (с заполненной защитой — сохранить после успеха)
    caddy_env: dict = field(default_factory=dict)
    caddy_keys: list = field(default_factory=list)
    tinyauth: tuple | None = None  # (домен входа, users.txt)
    email: str | None = None
    reset_portal: bool = False

    def fragment(self) -> str:
        if self.kind == "nginx":
            return _nginx_rebuild(self.groups, self.tinyauth, self.email)
        return _caddy_rebuild(self.groups, self.caddy_env, self.caddy_keys, self.reset_portal)

    def script(self) -> str:
        return scripts.PRELUDE + self.fragment()

    def check(self) -> tuple[str, str | None]:
        """Домен и X-Api-Key для проверки после применения."""
        if self.panels:
            return self.panels[0].domain, pauth.xkey(self.panels[0])
        return _all(self.groups)[0].domain, None


def sname(kind: str, obj_id) -> str:
    return f"{kind}{obj_id}"


# ------------------------------------------------------------------ готовые наборы сайтов
def panel_sites(p: db.Panel, link_extractor: bool | None = None, ct: dict | None = None) -> list[Site]:
    """Панель (+защита) и домен подписки (через Link Extractor, если он стоит)."""
    ct = ct or {}
    le = p.link_extractor if link_extractor is None else link_extractor
    c = pauth.conf(p)
    auth = None
    if p.protected:
        auth = {"id": p.id, "route": pauth.route(p), "mfa": c.get("mfa", True), "api": c.get("api", "protected"),
                "trusted": (ct or {}).get("_trusted") or []}
    site = Site(p.domain, f"{ct.get('panel', 'remnawave')}:3000", auth=auth)
    if le and p.le_on_panel is not False and p.sub_local:
        le_up = f"{ct.get('le', 'link-extractor')}:3020"
        site.html_upstream = le_up  # экстрактор встраивает пункт меню в панель
        site.routes = [Route("/link-extractor", le_up, exact=True), Route("/link-extractor/", le_up)]
    sites = [site]
    if p.protected and c.get("kind") == "nginx" and c.get("ta_domain"):
        sites.append(Site(c["ta_domain"], TINYAUTH_UP))
    if p.sub_domain and p.sub_local:
        up = f"{ct.get('le', 'link-extractor')}:3020" if le else f"{ct.get('subpage', 'remnawave-subscription-page')}:3010"
        sites.append(Site(p.sub_domain, up))
    return sites


def panel_cookie(p: db.Panel) -> str | None:
    """Значение X-Api-Key (для API через домен панели) или None."""
    return pauth.xkey(p)


def login_url(p: db.Panel) -> str:
    return pauth.login_url(p)


def bedolaga_sites(hooks_domain: str, bot_ct: str = "remnawave_bot") -> list[Site]:
    return [Site(hooks_domain, f"{bot_ct}:8080")]


def cabinet_sites(cabinet_domain: str, api_upstream: str, front_ct: str = "cabinet_frontend") -> list[Site]:
    return [Site(cabinet_domain, f"{front_ct}:80", [Route("/api/", api_upstream, strip=True)])]


async def containers(server: db.Server) -> dict:
    """Имена контейнеров на сервере (из последнего обнаружения): panel, subpage, le, bot, cabinet."""
    import json
    raw = await db.setting(f"ct:{server.id}")
    return json.loads(raw) if raw else {}


async def plan(server: db.Server, kind: str | None = None, override: list | None = None,
               extra: list | None = None, email: str | None = None) -> Plan:
    """Все сайты прокси сервера: панели, боты Bedolaga, кабинеты (+extra). override — несохранённые
    версии панелей (по id). Для защищённых панелей заполняет логин/ключи под kind."""
    kind = kind or kind_of(server)
    ct = await containers(server)
    bot_ct = ct.get("bot", "remnawave_bot")
    ov = {p.id: p for p in (override or [])}
    panels = [ov.pop(p.id, p) for p in await db.all_(db.Panel, db.Panel.server_id == server.id)] + list(ov.values())
    groups, env, keys, ta = [], {}, [], None
    for p in panels:
        if p.protected:
            c = pauth.ensure(p, kind)
            if kind == "caddy":
                env.setdefault("AUTH_TOKEN_LIFETIME", "3600")
                env.setdefault("AUTHP_ADMIN_USER", c["user"])
                env.setdefault("AUTHP_ADMIN_EMAIL", c["email"])
                env.setdefault("AUTHP_ADMIN_SECRET", c["pass"])
                if "ckey_json" not in c:
                    c["ckey_json"] = pauth.caddy_key_json(c)
                    pauth.set_conf(p, c)
                keys.append((env["AUTHP_ADMIN_USER"], c["ckey_json"]))
            elif c.get("ta_domain") and not ta:
                sig = f"{c['user']}|{c['pass']}|{c['ta_pass']}"
                if c.get("ta_sig") != sig:
                    c["ta_users"], c["ta_sig"] = pauth.tinyauth_users(c), sig
                    pauth.set_conf(p, c)
                ta = (c["ta_domain"], c["ta_users"])
        sub_srv = int(await db.setting(f"sub_srv:{p.id}") or 0)
        pct = dict(ct)
        if p.protected and p.link_extractor and sub_srv and not p.sub_local:
            ip = await _ip_of(sub_srv)
            if ip:
                pct["_trusted"] = [ip]  # экстрактор на сервере подписки ходит в API панели без X-Api-Key
        groups.append((sname("panel", p.id), panel_sites(p, ct=pct)))
    for p in await db.all_(db.Panel):
        if p.server_id != server.id and not p.sub_local and p.sub_domain \
                and int(await db.setting(f"sub_srv:{p.id}") or 0) == server.id:
            up = f"{ct.get('le', 'link-extractor')}:3020" if p.link_extractor \
                else f"{ct.get('subpage', 'remnawave-subscription-page')}:3010"
            groups.append((sname("sub", p.id), [Site(p.sub_domain, up)]))
    for b in await db.all_(db.Bedolaga):
        if b.server_id == server.id and b.hooks_domain:
            groups.append((sname("bedolaga", b.id), bedolaga_sites(b.hooks_domain, bot_ct)))
        if b.cabinet and b.cabinet_domain:
            cab_srv = int(await db.setting(f"cabinet_srv:{b.id}") or b.server_id or 0)
            if cab_srv == server.id:
                api = f"{bot_ct}:8080" if cab_srv == b.server_id else f"https://{b.hooks_domain}"
                groups.append((sname("cabinet", b.id),
                               cabinet_sites(b.cabinet_domain, api, ct.get("cabinet", "cabinet_frontend"))))
    if int(await db.setting("web_srv") or 0) == server.id and await db.setting("web_domain"):
        groups.append(("vpnmaster", [Site(await db.setting("web_domain"), "vpn-master:8088")]))  # API расширения
    taken = {s.domain for s in _all(groups)}
    for name, ss in extra or []:
        ss = [s for s in ss if s.domain not in taken]
        if ss:
            groups.append((name, ss))
    return Plan(kind, groups, panels, env, keys, ta, email or await db.setting("acme_email"))


async def _ip_of(server_id: int) -> str | None:
    import asyncio
    import ipaddress
    import socket
    s = await db.get(db.Server, server_id)
    if not s:
        return None
    try:
        ipaddress.ip_address(s.host)
        return s.host
    except ValueError:
        pass
    try:
        return await asyncio.get_running_loop().run_in_executor(None, socket.gethostbyname, s.host)
    except OSError:
        return None


async def server_groups(server: db.Server) -> list[tuple[str, list[Site]]]:
    return (await plan(server)).groups


# ------------------------------------------------------------------ применение с проверкой/откатом
def _health(domain: str, xkey: str | None) -> str:
    hdr = f"-H {q('X-Api-Key: ' + xkey)}" if xkey else ""
    return f"""vm_health(){{
  for i in $(seq 1 18); do
    code=$(curl -sk -o /dev/null -w '%{{http_code}}' --max-time 8 --resolve {q(domain)}:443:127.0.0.1 {hdr} https://{domain}/api/system/stats || true)
    case "$code" in 2*|3*|401|403|404) log "Панель через прокси отвечает: HTTP $code"; return 0;; esac
    sleep 5
  done
  echo "!! Панель через новый прокси не отвечает (последний код: $code)"; return 1
}}
"""


def takeover_script(pl: Plan) -> str:
    """Бэкапит и останавливает текущий прокси (80/443), ставит наш со всеми сайтами сервера,
    проверяет панель, при ошибке — откат."""
    domain, xkey = pl.check()
    return scripts.PRELUDE + f"""
need_docker
: > /tmp/vm_moved
BK=/opt/vpn-master-backup/proxy-$(date +%Y%m%d-%H%M%S)
mkdir -p "$BK"
log "Бэкап текущего прокси → $BK"
OURS="$(docker ps --format '{{{{.Names}}}}' | grep -xE 'caddy|nginx' || true)"
for c in $(docker ps --format '{{{{.Names}}}}|{{{{.Ports}}}}' | grep -E ':(80|443)->' | cut -d'|' -f1); do
  wd=$(docker inspect -f '{{{{ index .Config.Labels "com.docker.compose.project.working_dir" }}}}' "$c" 2>/dev/null || true)
  if [ -n "$wd" ] && [ -f "$wd/.vpn-master" ]; then
    case "$wd" in {scripts.CADDY_DIR if pl.kind == "caddy" else scripts.NGINX_DIR}) continue;; esac
  fi
  echo "$c|$wd" >> "$BK/containers"
  [ -n "$wd" ] && [ -d "$wd" ] && cp -a "$wd" "$BK/$(basename "$wd")-$c"
  log "Останавливаю $c ($wd)"
  if [ -n "$wd" ] && [ -f "$wd/.vpn-master" ]; then (cd "$wd" && docker compose down) || docker stop "$c" >/dev/null
  else docker stop "$c" >/dev/null; fi
done
for s in nginx caddy apache2 angie haproxy; do
  if systemctl is-active --quiet "$s" 2>/dev/null; then
    echo "$s" >> "$BK/services"; [ -d "/etc/$s" ] && cp -a "/etc/$s" "$BK/etc-$s"
    log "Останавливаю сервис $s"; systemctl stop "$s"
  fi
done

vm_rollback(){{
  log "ОТКАТ: возвращаю прежний прокси"
  for d in {scripts.CADDY_DIR} {scripts.NGINX_DIR}; do
    if [ -f "$d/.vpn-master" ] && ! echo "$OURS" | grep -qx "$(basename "$d")"; then (cd "$d" && docker compose down) || true; fi
  done
  while IFS='|' read -r orig bak; do [ -n "$bak" ] && rm -rf "$orig" && mv "$bak" "$orig"; done < /tmp/vm_moved
  [ -f "$BK/containers" ] && while IFS='|' read -r c wd; do
    if [ -n "$wd" ] && [ -f "$wd/.vpn-master" ]; then (cd "$wd" && docker compose up -d) || true; else docker start "$c" >/dev/null 2>&1 || true; fi
  done < "$BK/containers"
  [ -f "$BK/services" ] && while read -r s; do systemctl start "$s" || true; done < "$BK/services"
  log "Откат завершён, бэкап: $BK"
}}
vm_apply(){{
(
{pl.fragment()}
)
}}
{_health(domain, xkey)}
if vm_apply && vm_health; then
  log "Готово. Бэкап старого прокси: $BK"
  mark BACKUP "$BK"
else
  vm_rollback; exit 1
fi
"""


def kind_of(server: db.Server | None) -> str:
    return server.proxy if server and server.proxy else "caddy"


async def apply(bot, chat_id: int, server: db.Server, title: str, *, kind: str | None = None,
                override: list | None = None, extra: list | None = None, email: str | None = None,
                takeover: bool = False, reset_portal: bool = False):
    """Пересобрать прокси сервера целиком. takeover — с остановкой чужого/другого прокси, проверкой и откатом
    (так же делается переход Caddy ⇄ Nginx). После успеха сохраняет сервер и панели, Bedolaga получает
    актуальный X-Api-Key."""
    from .runner import run_task
    kind = kind or kind_of(server)
    before = {p.id: pauth.xkey(p) for p in await db.all_(db.Panel, db.Panel.server_id == server.id)}
    pl = await plan(server, kind, override, extra, email)
    pl.reset_portal = reset_portal
    if not pl.groups:
        return None
    res = await run_task(bot, chat_id, server, title, takeover_script(pl) if takeover else pl.script())
    if res.ok:
        server.proxy = kind
        await db.save(server)
        for p in pl.panels:
            p.managed_proxy = True
            p = await db.save(p)
            if pauth.xkey(p) != before.get(p.id):
                await sync_bedolaga_token(bot, chat_id, p)
    res.plan = pl
    return res


def bedolaga_auth_env(xkey: str | None) -> dict:
    """Bedolaga за защитой панели: AUTH_TYPE=caddy → X-Api-Key: <ключ>, Authorization: Bearer <API-токен>."""
    if xkey:
        return {"REMNAWAVE_AUTH_TYPE": "caddy", "REMNAWAVE_CADDY_TOKEN": xkey, "REMNAWAVE_SECRET_KEY": ""}
    return {"REMNAWAVE_AUTH_TYPE": "api_key", "REMNAWAVE_CADDY_TOKEN": "", "REMNAWAVE_SECRET_KEY": ""}


async def sync_bedolaga_token(bot, chat_id: int, panel: db.Panel) -> None:
    """Всем ботам Bedolaga этой панели — актуальный X-Api-Key."""
    from .runner import run_task
    env = bedolaga_auth_env(panel_cookie(panel))
    for b in await db.all_(db.Bedolaga, db.Bedolaga.panel_id == panel.id):
        srv = await db.get(db.Server, b.server_id)
        if srv:
            await run_task(bot, chat_id, srv, f"Bedolaga {b.name}: доступ к панели", scripts.bedolaga_env(b.compose_file, env, b.install_dir))

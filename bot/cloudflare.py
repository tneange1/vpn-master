"""Cloudflare API v4 (DNS): https://developers.cloudflare.com/api/
Авторизация: API Token → Authorization: Bearer; Global API Key → X-Auth-Email + X-Auth-Key."""
import httpx

BASE = "https://api.cloudflare.com/client/v4"
PROXIABLE = {"A", "AAAA", "CNAME"}
SIMPLE = ["A", "AAAA", "CNAME", "TXT", "MX", "NS", "PTR"]
DATA_TYPES = ["SRV", "CAA", "HTTPS", "SVCB", "TLSA", "SSHFP", "DS", "DNSKEY", "CERT", "NAPTR", "SMIMEA", "URI", "LOC"]
ALL_TYPES = SIMPLE + DATA_TYPES


class CfError(Exception):
    pass


class CF:
    def __init__(self, token: str, email: str | None = None):
        self.token, self.email = token, email

    def _headers(self) -> dict:
        if self.email:
            return {"X-Auth-Email": self.email, "X-Auth-Key": self.token}
        return {"Authorization": f"Bearer {self.token}"}

    async def req(self, method: str, path: str, **kw):
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.request(method, BASE + path, headers=self._headers(), **kw)
        try:
            d = r.json()
        except ValueError:
            raise CfError(f"HTTP {r.status_code}") from None
        if not d.get("success"):
            errs = d.get("errors") or [{"message": f"HTTP {r.status_code}"}]
            msg = "; ".join(f"{e.get('code', '')} {e.get('message', '')}".strip() for e in errs)
            for e in errs:
                for ch in e.get("error_chain") or []:
                    msg += f"; {ch.get('message')}"
            raise CfError(msg)
        return d

    async def verify(self) -> str:
        """Проверка ключа → строка-описание."""
        if self.email:
            u = (await self.req("GET", "/user"))["result"]
            return f"Global API Key · {u.get('email')}"
        try:
            t = (await self.req("GET", "/user/tokens/verify"))["result"]
            return f"API Token · {t.get('status')}"
        except CfError:
            # токены уровня аккаунта проверяются иначе — достаточно, что видны зоны
            await self.req("GET", "/zones", params={"per_page": 5})
            return "API Token"

    async def zones(self, page: int = 1, per_page: int = 50) -> tuple[list, dict]:
        d = await self.req("GET", "/zones", params={"page": page, "per_page": per_page, "order": "name"})
        return d["result"], d.get("result_info") or {}

    async def all_zones(self) -> list:
        out, page = [], 1
        while True:
            z, info = await self.zones(page)
            out += z
            if page >= (info.get("total_pages") or 1):
                return out
            page += 1

    async def zone(self, zid: str) -> dict:
        return (await self.req("GET", f"/zones/{zid}"))["result"]

    async def records(self, zid: str, page: int = 1, per_page: int = 10, type_: str | None = None,
                      name: str | None = None) -> tuple[list, dict]:
        params = {"page": page, "per_page": per_page, "order": "type"}
        if type_:
            params["type"] = type_
        if name:
            params["name.contains"] = name
        d = await self.req("GET", f"/zones/{zid}/dns_records", params=params)
        return d["result"], d.get("result_info") or {}

    async def all_records(self, zid: str) -> list:
        out, page = [], 1
        while True:
            r, info = await self.records(zid, page, 100)
            out += r
            if page >= (info.get("total_pages") or 1):
                return out
            page += 1

    async def record(self, zid: str, rid: str) -> dict:
        return (await self.req("GET", f"/zones/{zid}/dns_records/{rid}"))["result"]

    async def create(self, zid: str, body: dict) -> dict:
        return (await self.req("POST", f"/zones/{zid}/dns_records", json=body))["result"]

    async def patch(self, zid: str, rid: str, body: dict) -> dict:
        return (await self.req("PATCH", f"/zones/{zid}/dns_records/{rid}", json=body))["result"]

    async def delete(self, zid: str, rid: str) -> None:
        await self.req("DELETE", f"/zones/{zid}/dns_records/{rid}")


def parse_data(type_: str, text: str) -> dict:
    """Записи со структурой: SRV «приоритет вес порт цель», CAA «флаги тег значение», остальное — JSON."""
    import json
    t = text.strip()
    if t.startswith("{"):
        return json.loads(t)
    parts = t.split()
    if type_ == "SRV" and len(parts) == 4:
        return {"priority": int(parts[0]), "weight": int(parts[1]), "port": int(parts[2]), "target": parts[3]}
    if type_ == "CAA" and len(parts) >= 3:
        return {"flags": int(parts[0]), "tag": parts[1], "value": " ".join(parts[2:]).strip('"')}
    if type_ in ("HTTPS", "SVCB") and len(parts) >= 2:
        return {"priority": int(parts[0]), "target": parts[1], "value": " ".join(parts[2:])}
    raise ValueError("ожидаю JSON-объект data, например {\"usage\":3,\"selector\":1,\"matching_type\":1,\"certificate\":\"…\"}")

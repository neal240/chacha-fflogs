"""Read-only FF Logs v2 client. No QQ information enters GraphQL."""
import asyncio
import base64
import difflib
import json
import math
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path

import aiohttp

ROOT = Path(__file__).parent
WORLD = "{worldData{expansions{zones{name encounters{id name}}}}}"
CHAR = """query Card($player:String!, $server:String!){
 characterData { character(name:$player, serverSlug:$server, serverRegion:"cn") {
 id name hidden %s
 } } }"""
SERVERS = """红玉海 神意之地 拉诺西亚 幻影群岛 萌芽池 宇宙和音 沃仙曦染 晨曦王座
白银乡 白金幻象 神拳痕 潮风亭 旅人栈桥 拂晓之间 龙巢神殿 梦羽宝境
紫水栈桥 延夏 静语庄园 摩杜纳 海猫茶屋 柔风海湾 琥珀原
水晶塔 银泪湖 太阳海岸 伊修加德 红茶川 萨雷安 加雷马 云冠群岛""".split()


class QueryError(Exception):
    """A safe message that may be shown to the requester."""


@dataclass(frozen=True)
class Duty:
    code: str
    title: str
    image: int
    ids: tuple[int, ...]
    english: str = ""


@dataclass(frozen=True)
class Record:
    duty: Duty
    score: float | None = None
    job: str = ""
    rdps: float | None = None
    kills: int | None = None
    partial: bool = False


@dataclass(frozen=True)
class Card:
    name: str
    server: str
    tier: str
    savage: tuple[Record, ...]
    ultimate: tuple[Record, ...]

    @property
    def incomplete(self):
        return any(r.partial for r in self.savage + self.ultimate)


def load_raids(file=ROOT / "raids.json"):
    data = json.loads(file.read_text("utf-8"))
    def read(key):
        rows = tuple(Duty(code, title, img, tuple(ids), *opt)
                     for code, title, img, ids, *opt in data[key])
        if not rows or any(not r.ids or any(type(i) is not int or i <= 0 for i in r.ids) for r in rows):
            raise ValueError("战斗编号必须是正整数")
        return rows
    return data["tier"], read("savage"), read("ultimate")


def normalized(name):
    key = re.sub("[^a-z0-9]", "", name.lower())
    return key.removeprefix("the").removesuffix("ultimate")


def expand_ultimates(duties, world):
    # FF Logs reissues old fights with new encounter IDs in new expansions.
    discovered = {}
    for expansion in world["expansions"]:
        for zone in expansion.get("zones") or ():
            for encounter in zone.get("encounters") or ():
                key = normalized(encounter["name"])
                discovered.setdefault(key, set()).add(int(encounter["id"]))
    if not discovered:
        raise QueryError("FF Logs 暂时无法提供副本目录，请稍后再试。")
    return tuple(replace(d, ids=tuple(sorted(set(d.ids) | discovered.get(normalized(d.english), set()))))
                 for d in duties)


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and n >= 0 else None


def best_record(duty, fields):
    # Never combine the profession of one parse with the zone's max damage.
    best = None
    kills, complete_counts, partial = 0, True, False
    for eid in duty.ids:
        data = fields.get(f"e{eid}")
        if not isinstance(data, dict) or not isinstance(data.get("ranks"), list):
            partial = True
            complete_counts = False
            continue
        count = number(data.get("totalKills"))
        if count is None:
            complete_counts = False
        else:
            kills += int(count)
        for rank in data["ranks"]:
            score = number(rank.get("rankPercent"))
            if score is None:
                score = number(rank.get("historicalPercent"))
            if score is None or score > 100:
                continue
            amount = number(rank.get("rDPS"))
            if amount is None:
                amount = number(rank.get("amount"))
            candidate = (score, amount if amount is not None else -1, str(rank.get("spec") or ""))
            if best is None or candidate > best:
                best = candidate
    result = Record(duty, kills=kills if complete_counts else None, partial=partial)
    if best is None:
        return result
    score, amount, job = best
    return replace(result, score=score, job=job, rdps=amount if amount >= 0 else None)


def missing(server):
    hints = difflib.get_close_matches(server, SERVERS, n=2, cutoff=0.55)
    if server not in SERVERS and hints:
        return QueryError("找不到角色，请核对服务器。你是否想查 " + " 或 ".join(hints) + "？")
    return QueryError("未找到公开角色，请核对角色名、服务器和 FF Logs 公开状态。")


class Client:
    TOKEN = "https://www.fflogs.com/oauth/token"
    ENDPOINT = "https://www.fflogs.com/api/v2/client"

    def __init__(self, session, client_id, secret, raids=None, partition=None):
        self.session = session
        self.client_id, self.secret = client_id, secret
        self.tier, self.savage, self.ultimate = raids or load_raids()
        self.partition = partition
        self.token, self.expires = "", 0
        self.catalog_until = 0
        self.auth_lock = asyncio.Lock()
        self.catalog_lock = asyncio.Lock()
        self.backoff_until = 0

    async def _request(self, url, **kwargs):
        if time.monotonic() < self.backoff_until:
            raise QueryError("FF Logs 正在限流，请稍后再试。")
        try:
            async with self.session.post(url, allow_redirects=False, **kwargs) as res:
                if res.status == 429:
                    self.backoff_until = time.monotonic() + 60
                    raise QueryError("FF Logs 正在限流，请稍后再试。")
                if res.status == 401 and url == self.ENDPOINT:
                    return None
                if res.status in (401, 403) or (url == self.TOKEN and res.status == 400):
                    raise QueryError("FF Logs 拒绝访问，请管理员检查 API 凭据及网络。")
                if res.status != 200:
                    raise QueryError("FF Logs 查询失败，请稍后重试。")
                result = await res.json(content_type=None)
                if not isinstance(result, dict):
                    raise ValueError
                return result
        except (aiohttp.ClientError, TimeoutError, ValueError):
            raise QueryError("无法连接 FF Logs，请稍后重试。") from None

    async def _token(self):
        async with self.auth_lock:
            if not self.client_id or not self.secret:
                raise QueryError("尚未配置 FF Logs API，请联系麦麦管理员。")
            if self.token and self.expires > time.monotonic():
                return self.token
            basic = base64.b64encode(f"{self.client_id}:{self.secret}".encode()).decode("ascii")
            obj = await self._request(self.TOKEN, headers={"Authorization": "Basic " + basic},
                                      data={"grant_type": "client_credentials"})
            if not obj.get("access_token"):
                raise QueryError("FF Logs 授权失败，请检查 API 配置。")
            self.token = obj["access_token"]
            self.expires = time.monotonic() + max(0, int(obj.get("expires_in", 3600)) - 60)
            return self.token

    async def graphql(self, query, variables=None):
        for _ in range(2):
            token = await self._token()
            result = await self._request(self.ENDPOINT, headers={"Authorization": "Bearer " + token,
                                                                 "Accept-Language": "en"},
                                         json={"query": query, "variables": variables or {}})
            if result is not None:
                if not isinstance(result.get("data"), dict):
                    raise QueryError("FF Logs 没有返回有效数据，请检查接口状态。")
                return result
            if self.token == token:
                self.token = ""
        raise QueryError("FF Logs 授权过期，请联系管理员。")

    async def _catalog(self):
        async with self.catalog_lock:
            if time.monotonic() >= self.catalog_until:
                result = await self.graphql(WORLD)
                if result.get("errors") or not result["data"].get("worldData"):
                    raise QueryError("FF Logs 副本目录查询失败，稍后再试。")
                self.ultimate = expand_ultimates(self.ultimate, result["data"]["worldData"])
                self.catalog_until = time.monotonic() + 21600

    async def _character(self, player, server, fields=""):
        obj = await self.graphql(CHAR % fields, {"player": player, "server": server})
        char = (obj["data"].get("characterData") or {}).get("character")
        if not char:
            if obj.get("errors"):
                raise QueryError("角色查询失败，请检查公开状态或稍后重试。")
            raise missing(server)
        if char.get("hidden") is True:
            raise QueryError("该角色已隐藏战绩。")
        if char.get("hidden") is not False or not char.get("id") or not char.get("name"):
            raise QueryError("无法确认角色的公开状态。")
        for error in obj.get("errors") or ():
            path = error.get("path") or []
            if not path or not re.fullmatch(r"e[0-9]+", str(path[-1])):
                raise QueryError("FF Logs 数据不完整，请稍后再试。")
            char[path[-1]] = None
        return char

    async def verify(self, player, server):
        return (await self._character(player, server))["name"]

    async def fetch(self, player, server):
        await self._catalog()
        fields = []
        for duty in self.savage + self.ultimate:
            difficulty = 100 if duty.english else 101
            partition = -1 if duty.english else self.partition
            part = "" if partition is None else f", partition:{int(partition)}"
            for eid in duty.ids:
                fields.append(f"e{eid}:encounterRankings(encounterID:{eid},difficulty:{difficulty},"
                              f"metric:rdps,timeframe:Historical{part})")
        raw = {}
        identity = None
        for start in range(0, len(fields), 10):
            char = await self._character(player, server, "\n".join(fields[start:start + 10]))
            if identity is not None and char["id"] != identity:
                raise QueryError("角色信息发生了变化，请重新查询。")
            identity = char["id"]
            raw.update(char)
        if not any(isinstance(v, dict) and isinstance(v.get("ranks"), list) for v in raw.values()):
            raise QueryError("未取得有效排名数据，请稍后再试。")
        return Card(raw["name"], server, self.tier,
                    tuple(best_record(d, raw) for d in self.savage),
                    tuple(best_record(d, raw) for d in self.ultimate))

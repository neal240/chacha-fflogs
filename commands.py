"""SnowLuma command parsing and user-scoped bindings."""
import asyncio
import re
import sqlite3
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .fflogs import QueryError
from .render import render

HELP = """插插你的罗格斯
/logs 示例角色 银泪湖　直接查角色
/logs 绑定 示例角色 银泪湖　绑定自己
/logs　查看已绑定角色
/logs @群友　查看对方绑定
/logs 锐评我　点评自己的战绩
/logs 锐评 @群友　点评群友的战绩
/logs 锐评 角色名 服务器　点评指定角色
锐评会进入麦麦当前会话。
/logs 解绑　删除自己的绑定
绑定后其他群友也可通过 @ 查询。"""
FORMAT = "用法：/logs 角色名 服务器，或发送 /logs 帮助"
QQ = re.compile(r"[1-9][0-9]{4,15}")
MAX_CACHE_SECONDS = 300
PREFIX = re.compile(r"^/logs(?=\s|$)", re.I)
NAME = re.compile(r"[\w\u3400-\u9fff·'’\-]{1,24}")
SERVER = re.compile(r"[\u3400-\u9fff]{2,12}")


@dataclass(frozen=True)
class Command:
    account: str
    sender: str
    group: str
    message_id: str
    args: tuple[str, ...]
    mention: str = ""
    malformed: bool = False
    review: bool = False

    @property
    def route(self):
        return (self.account, self.group, "" if self.group else self.sender)


def parse(message):
    if message.get("platform") != "qq" or message.get("is_notify"):
        return None
    info = message.get("message_info") or {}
    extra = info.get("additional_config") or {}
    if extra.get("client_type") not in (None, "", "snowluma"):
        return None
    account = str(message.get("account_id") or "")
    sender = str(extra.get("identity_original_user_id") or (info.get("user_info") or {}).get("user_id") or "")
    group_info = info.get("group_info")
    group = str((group_info or {}).get("group_id") or "")
    parts, at, invalid = [], [], False
    for seg in message.get("raw_message") or []:
        kind, data = seg.get("type"), seg.get("data")
        if kind == "text" and isinstance(data, str):
            parts.append(data)
        elif kind == "at" and isinstance(data, dict):
            target = str(data.get("target_user_id") or "")
            if target == account and not "".join(parts).strip():
                continue
            if not "".join(parts).strip():
                return None
            at.append(target)
            parts.append(" ")
        elif kind != "reply":
            invalid = True
    text = "".join(parts).strip()
    prefix = PREFIX.match(text)
    if not prefix:
        return None
    body = text[prefix.end():].strip()
    review = bool(re.match(r"^锐评(?:一下)?(?:我|\s|$)", body))
    if review:
        body = re.sub(r"^锐评(?:一下)?", "", body).strip()
        if re.fullmatch(r"(?:我)?(?:\s*的?\s*logs)?[！!。？?]?", body, re.I):
            if at and body.startswith("我"):
                invalid = True
            body = ""
    args = tuple(body.split())
    if at and (len(at) != 1 or args or not group or not QQ.fullmatch(at[0]) or at[0] == account):
        invalid = True
    if group_info is not None and not QQ.fullmatch(group):
        sender = ""  # A damaged group route must never turn into a private reply.
    return Command(account, sender, group, str(message.get("message_id") or ""),
                   args, at[0] if at else "", invalid, review)


def valid_pair(args):
    return (len(args) == 2 and NAME.fullmatch(args[0]) and not args[0].isdigit()
            and SERVER.fullmatch(args[1]) and args[0] not in ("绑定", "解绑", "帮助"))


class Bindings:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.file = directory / "bindings.sqlite3"
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS bindings (qq TEXT PRIMARY KEY, player TEXT NOT NULL, server TEXT NOT NULL)")
        self.file.chmod(0o600)

    def get(self, qq):
        with closing(sqlite3.connect(self.file)) as db:
            return db.execute("SELECT player, server FROM bindings WHERE qq=?", (qq,)).fetchone()

    def set(self, qq, character):
        with closing(sqlite3.connect(self.file)) as db, db:
            if character is None:
                return db.execute("DELETE FROM bindings WHERE qq=?", (qq,)).rowcount
            db.execute("INSERT OR REPLACE INTO bindings VALUES(?,?,?)", (qq, *character))


class Commands:
    def __init__(self, client, bindings, ttl=MAX_CACHE_SECONDS):
        self.client, self.bindings = client, bindings
        self.ttl = max(0, min(ttl, MAX_CACHE_SECONDS))
        self.cache = OrderedDict()
        self.pending = {}
        self.slots = asyncio.Semaphore(3)
        self.user_locks = [asyncio.Lock() for _ in range(64)]

    def configure(self, client, ttl):
        ttl = max(0, min(ttl, MAX_CACHE_SECONDS))
        if client is not self.client or self.ttl != ttl:
            self.clear_cache()
            self.client, self.ttl = client, ttl

    async def _picture(self, key, player, server, client):
        async with self.slots:
            data = await client.fetch(player, server)
            image = await asyncio.to_thread(render, data)
            if client is self.client and self.ttl and not data.incomplete:
                # Expire idle cards too. The timer holds the key, never the PNG.
                timer = asyncio.get_running_loop().call_later(self.ttl, self.cache.pop, key, None)
                self.cache[key] = (timer, (image, data))
                while len(self.cache) > 48:
                    oldest = next(iter(self.cache))
                    old_timer, _ = self.cache.pop(oldest)
                    old_timer.cancel()
            return image, data

    async def picture(self, player, server):
        return (await self.card(player, server))[0]

    async def card(self, player, server):
        key = (player.casefold(), server)
        if key in self.cache:
            timer = self.cache[key][0]
            if timer.when() > asyncio.get_running_loop().time():
                return self.cache[key][1]
            # The timer may still be queued when a new request arrives.
            timer.cancel()
            del self.cache[key]
        pending_key = (self.client, key)
        if pending_key not in self.pending:
            task = asyncio.create_task(self._picture(key, player, server, self.client))
            self.pending[pending_key] = task
            def done(future):
                self.pending.pop(pending_key, None)
                if not future.cancelled():
                    future.exception()
            task.add_done_callback(done)
        return await asyncio.shield(self.pending[pending_key])

    async def resolve(self, cmd):
        if cmd.args:
            if valid_pair(cmd.args):
                return cmd.args
            raise QueryError(FORMAT)
        character = await asyncio.to_thread(self.bindings.get, cmd.mention or cmd.sender)
        if not character:
            raise QueryError("对方还没有绑定角色。" if cmd.mention else "请先发送 /logs 绑定 角色名 服务器")
        return character

    async def handle(self, cmd):
        if cmd.malformed:
            return FORMAT
        args = cmd.args
        if args == ("帮助",):
            return HELP
        async with self.user_locks[hash(cmd.sender) % len(self.user_locks)]:
            if args == ("解绑",):
                removed = await asyncio.to_thread(self.bindings.set, cmd.sender, None)
                return "已解除绑定。" if removed else "你还没有绑定角色。"
            if args and args[0] == "绑定":
                if not valid_pair(args[1:]):
                    return FORMAT
                player, server = args[1:]
                async with self.slots:
                    canonical = await self.client.verify(player, server)
                await asyncio.to_thread(self.bindings.set, cmd.sender, (canonical, server))
                return f"已绑定 {canonical} · {server}。群友可通过 @ 查询，发送 /logs 解绑 可移除。"
            player, server = await self.resolve(cmd)
        return await self.picture(player, server)

    async def close(self):
        tasks = list(self.pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.clear_cache()

    def clear_cache(self):
        for timer, _ in self.cache.values():
            timer.cancel()
        self.cache.clear()

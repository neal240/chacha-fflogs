"""插插你的罗格斯 · MaiBot 1.4.11 / SnowLuma."""
import asyncio
import base64
import os
import time
from collections import OrderedDict

import aiohttp
from maibot_sdk import Field, HookHandler, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import HookMode, HookOrder

from .commands import Bindings, Commands, MAX_CACHE_SECONDS, QQ, parse
from .fflogs import Client, QueryError, load_raids
from .review import Request, Reviews, ReviewSettings

API = "maibot-team.snowluma-adapter.adapter.snowluma."
PASS = {"action": "continue"}
STOP = {"action": "abort", "custom_result": {"reason": "FF Logs 插件已接管"}}


class Settings(PluginConfigBase):
    __ui_label__ = "查询范围与频率"

    enabled: bool = Field(default=True, description="启用战绩查询", json_schema_extra={"label": "启用插件"})
    config_version: str = Field(default="1.2.0", description="配置版本", json_schema_extra={"label": "配置版本"})
    all_groups: bool = Field(
        default=True, description="开启后允许所有已接入的群使用指令",
        json_schema_extra={"label": "开放所有群聊", "hint": "关闭后只允许下方列出的群使用。留空则所有群都不能用。"})
    groups: list[str] = Field(
        default_factory=list, description="限制群聊时允许的群号",
        json_schema_extra={"label": "允许使用的群号", "hint": "每项填一个群号。开放所有群聊时忽略此列表。"})
    private: bool = Field(
        default=True, description="开启后允许所有已接入的私聊使用指令",
        json_schema_extra={"label": "开放所有私聊", "hint": "关闭后只允许下方列出的人私聊使用。留空则所有人都不能私聊使用。"})
    private_users: list[str] = Field(
        default_factory=list, description="限制私聊时允许的 QQ 号",
        json_schema_extra={"label": "允许私聊的 QQ 号", "hint": "每项填一个 QQ 号。只限制私聊，不影响群聊。"})
    cooldown: int = Field(
        default=5, ge=0, le=120, description="同一 QQ 查询冷却秒数",
        json_schema_extra={"label": "重复查询间隔（秒）", "hint": "同一个人再次查询要等多久。填 0 不限，最多 120 秒。"})
    cache_seconds: int = Field(
        default=MAX_CACHE_SECONDS, ge=0, le=MAX_CACHE_SECONDS, description="战绩卡最多缓存 5 分钟",
        json_schema_extra={"label": "战绩卡保留时间（秒）", "hint": "最多 300 秒（5 分钟），到期自动清除，重复查询不延长。填 0 关闭缓存。"})


class Credentials(PluginConfigBase):
    __ui_label__ = "战绩网站设置"
    __ui_order__ = 2

    client_id: str = Field(default="", description="战绩网站的客户端编号",
                           json_schema_extra={"label": "客户端编号", "hint": "填写在战绩网站创建客户端时获得的编号。"})
    client_secret: str = Field(default="", repr=False, description="战绩网站的客户端密钥",
                               json_schema_extra={"label": "客户端密钥", "x-widget": "password",
                                                  "hint": "填写与编号配套的密钥，请勿分享给他人。"})
    savage_partition: int = Field(default=0, ge=0, description="国服零式分区编号，0 使用最新分区",
                                  json_schema_extra={"label": "零式排名分区", "hint": "默认填 0 使用最新分区。仅在需要指定排名分区时修改。"})


class Config(PluginConfigBase):
    plugin: Settings = Field(default_factory=Settings)
    review: ReviewSettings = Field(default_factory=ReviewSettings)
    fflogs: Credentials = Field(default_factory=Credentials)


def remember(table, key, ttl, limit=1024):
    now = time.monotonic()
    if table.get(key, 0) > now:
        return False
    table[key] = now + ttl
    table.move_to_end(key)
    while len(table) > limit:
        table.popitem(last=False)
    return True


class LogsPlugin(MaiBotPlugin):
    config_model = Config

    def normalize_plugin_config(self, config_data):
        # Before 1.1.0 a nonempty group list implicitly restricted access.
        settings = (config_data or {}).get("plugin") or {}
        updates = {}
        if "all_groups" not in settings and settings.get("groups"):
            updates["all_groups"] = False
        ttl = settings.get("cache_seconds")
        if isinstance(ttl, int) and ttl > MAX_CACHE_SECONDS:
            updates["cache_seconds"] = MAX_CACHE_SECONDS
        if updates:
            config_data = {**config_data, "plugin": {**settings, **updates}}
            normalized, _ = super().normalize_plugin_config(config_data)
            return normalized, True
        return super().normalize_plugin_config(config_data)

    def __init__(self):
        super().__init__()
        self.tasks = set()
        self.seen, self.cooldowns, self.sent = OrderedDict(), OrderedDict(), OrderedDict()
        self.sending = {}
        self.session = self.commands = None
        self.reviews = Reviews(self)

    def _connection(self):
        api = self.config.fflogs
        client_id = (os.getenv("FFLOGS_CLIENT_ID") or api.client_id).strip()
        secret = (os.getenv("FFLOGS_CLIENT_SECRET") or api.client_secret).strip()
        return client_id, secret, api.savage_partition or None

    async def on_load(self):
        settings = self.config.plugin
        if not settings.enabled:
            return
        bindings = await asyncio.to_thread(Bindings, self.ctx.paths.data_dir)
        custom = self.ctx.paths.data_dir / "raids.json"
        self.raids = load_raids(custom) if custom.is_file() else load_raids()
        client_id, secret, partition = self._connection()
        if not client_id or not secret:
            self.ctx.logger.warning("插插你的罗格斯：请配置 FF Logs Client ID 和 Client Secret。")
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12, connect=5))
        client = Client(self.session, client_id, secret, self.raids, partition)
        self.commands = Commands(client, bindings, settings.cache_seconds)

    async def on_config_update(self, scope, config_data, version):
        if scope != "self":
            return
        # The host already applied the new config. Saving a prompt or length must
        # not unload the plugin and cancel a pending Replyer RPC.
        if not self.config.plugin.enabled:
            await self.on_unload()
        elif not self.commands:
            await self.on_load()
        else:
            current = self.commands.client
            client_id, secret, partition = self._connection()
            if (client_id, secret, partition) != (current.client_id, current.secret, current.partition):
                current = Client(self.session, client_id, secret, self.raids, partition)
            self.commands.configure(current, self.config.plugin.cache_seconds)
            self.reviews.refresh_access()

    async def on_unload(self):
        commands, self.commands = self.commands, None
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.reviews.clear()
        if commands:
            await commands.close()
        if self.session:
            await self.session.close()
            self.session = None

    def allowed(self, cmd):
        cfg = self.config.plugin
        if (not self.commands or not cfg.enabled or not QQ.fullmatch(cmd.sender)
                or not QQ.fullmatch(cmd.account) or cmd.sender == cmd.account or not cmd.message_id):
            return False
        if cmd.group:
            return cfg.all_groups or cmd.group in cfg.groups
        return cfg.private or cmd.sender in cfg.private_users

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def track_sent(self, account, message_id):
        remember(self.sent, (account, str(message_id)), 600)

    @Tool("fflogs_review", platforms="qq",
          description="仅当有人明确想听你锐评、点评或分析最终幻想十四国服战绩时调用。"
                      "传发起请求的原消息编号，自动识别原文的角色和服务器、真实提及的群友或本人。"
                      "仅当原话明确写出角色和服务器时才同时填这两项。不用于普通查分或追问。"
                      "调用成功会自动发图及评价，无需另行回复。",
          parameters={"type": "object", "additionalProperties": False, "required": ["msg_id"],
                      "properties": {"msg_id": {"type": "string", "description": "发起请求的消息前缀中的 msg_id"},
                                     "player": {"type": "string", "description": "原文中的角色名，可省略"},
                                     "server": {"type": "string", "description": "原文中的服务器名，可省略"}}})
    async def review_tool(self, msg_id="", player="", server="", stream_id="", chat_id="",
                          platform="", group_id="", **kwargs):
        cfg = self.config.review
        if (not cfg.allow_review or not cfg.planner or platform != "qq" or not stream_id
                or (chat_id and chat_id != stream_id) or not all(isinstance(x, str) for x in (player, server, stream_id))):
            return {"success": False, "error": "当前会话无法使用战绩锐评。"}
        req = self.reviews.select(stream_id, msg_id, group_id or "", player.strip(), server.strip())
        if req is None:
            return {"success": False, "error": "无法唯一匹配原消息，不要重复调用。请对方发送 /logs 锐评我、锐评 @群友 或锐评 角色名 服务器。"}
        error = self.reviews.start(req)
        if error:
            return {"success": False, "error": error}
        return {"success": True, "content": "已开始锐评，完成后自动回复。", "stop_after_execution": True}

    @HookHandler("maisaka.replyer.before_model_request", name="logs_review_image",
                 mode=HookMode.BLOCKING, order=HookOrder.LATE)
    async def review_image(self, **kwargs):
        return self.reviews.attach(kwargs) or PASS

    @HookHandler("chat.receive.before_process", name="logs_inbound",
                 mode=HookMode.BLOCKING, order=HookOrder.EARLY)
    async def inbound(self, message=None, **kwargs):
        if not message or not self.config.plugin.enabled or message.get("platform") != "qq":
            return PASS
        info = message.get("message_info") or {}
        account = str(message.get("account_id") or "")
        sender = str((info.get("user_info") or {}).get("user_id") or "")
        if account and account == sender:
            # SnowLuma may relay the outgoing message before send_msg returns.
            msg_id = str(message.get("message_id") or "")
            if self.sent.get((account, msg_id), 0) > time.monotonic():
                return STOP
            group = str((info.get("group_info") or {}).get("group_id") or "")
            for route, expected in self.sending.values():
                if route[:2] != (account, group):
                    continue
                for segment in message.get("raw_message") or []:
                    if expected is None and segment.get("type") in ("image", "picture"):
                        return STOP
                    if expected and segment.get("type") == "text" and segment.get("data") in (expected, expected + "\n"):
                        return STOP
            return PASS
        cmd = parse(message)
        if cmd is None:
            self.reviews.observe(message)
            return PASS
        settings = self.config.plugin
        if not self.allowed(cmd):
            return STOP
        if not remember(self.seen, (cmd.route, cmd.message_id), 120):
            return STOP
        if len(self.tasks) >= 32:
            return STOP
        if cmd.review:
            error = self.reviews.start(Request.from_message(cmd, message))
            if error and remember(self.cooldowns, (cmd.sender, "review_notice"), 5):
                self.spawn(self.notice(cmd, error))
            return STOP
        # A successful bind can be followed immediately by /logs.
        action = cmd.args[0] if cmd.args and cmd.args[0] in ("绑定", "解绑", "帮助") else "query"
        if action != "解绑" and not remember(self.cooldowns, (cmd.sender, action), settings.cooldown):
            return STOP
        self.spawn(self._run(cmd, self.commands))
        return STOP

    async def _run(self, cmd, commands):
        try:
            result = await commands.handle(cmd)
        except QueryError as exc:
            result = str(exc)
        except Exception as exc:
            self.ctx.logger.error("战绩查询失败（%s）", type(exc).__name__)
            result = "战绩查询失败，请稍后重试。"
        await self.notice(cmd, result)

    async def notice(self, cmd, result):
        try:
            async with asyncio.timeout(30):
                await self._send(cmd, result)
        except Exception as exc:
            # Never resend an unconfirmed message or fall back to the AI send path.
            self.ctx.logger.error("SnowLuma 回执未确认（%s），请检查适配器连接与公开 API。", type(exc).__name__)

    async def _api(self, name, **params):
        result = await self.ctx.api.call(API + name, version="1", **params)
        if isinstance(result, dict) and result.get("success") is True and "result" in result:
            result = result["result"]
        if not isinstance(result, dict) or result.get("success") is False:
            raise RuntimeError("SnowLuma API unavailable")
        return result

    async def _send(self, cmd, result):
        login = await self._api("system.get_login_info")
        if str(login.get("user_id")) != cmd.account:
            raise RuntimeError("SnowLuma account mismatch")
        if isinstance(result, bytes):
            file = "base64://" + base64.b64encode(result).decode("ascii")
            segment = {"type": "image", "data": {"file": file, "sub_type": 0}}
        else:
            segment = {"type": "text", "data": {"text": result}}
        target = ({"message_type": "group", "group_id": cmd.group} if cmd.group else
                  {"message_type": "private", "user_id": cmd.sender})
        token = object()
        self.sending[token] = (cmd.route, result if isinstance(result, str) else None)
        try:
            response = await self._api("message.send_msg", params={**target, "message": [segment]})
            if response.get("status") != "ok" or response.get("retcode", 0) != 0:
                raise RuntimeError("SnowLuma rejected message")
            sent_id = str((response.get("data") or {}).get("message_id") or "")
            if not sent_id:
                raise RuntimeError("No message receipt")
            self.track_sent(cmd.account, sent_id)
        finally:
            self.sending.pop(token, None)


def create_plugin():
    return LogsPlugin()

import asyncio
import base64
import importlib
import io
import json
import logging
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image
from src.plugin_runtime.runner.plugin_loader import PluginLoader
from sl import plugin as sl_plugin
from sl.codecs.inbound.message_codec import QQInboundCodec
from sl.profile import ProfileState, SNOWLUMA_PROFILE
from sl.services.action_service import QQActionService
from sl.services.query_service import QQQueryService

ROOT = Path(os.environ.get("TEST_PLUGIN_ROOT", Path(__file__).resolve().parents[1]))
loader = PluginLoader("1.4.11")
pid, candidate = loader._discover_single_candidate(ROOT)
meta = loader._load_single_plugin(pid, *candidate)
plugin = importlib.import_module(meta.module_name)
logs = importlib.import_module(meta.module_name + ".fflogs")
core = importlib.import_module(meta.module_name + ".commands")
draw = importlib.import_module(meta.module_name + ".render")

BOT, GROUP, A, B = "111111", "222222", "333333", "444444"
LOGGER = logging.getLogger("offline")
SAMPLES = {
    101: (99, "Samurai", 32186, 18), 102: (97, "Viper", 31492, 16),
    103: (96, "Samurai", 32507, 12), 104: (94, "Dragoon", 30824, 10),
    105: (92, "Samurai", 29917, 8), 1079: (93, "Viper", 26342, 6),
    1077: (98, "Samurai", 15438, 14), 1076: (87, "Dragoon", 10921, 9),
    1075: (74, "DarkKnight", 5283, 22), 1074: (96, "Bard", 4087, 13),
    9000: (99, "Samurai", 4579, 26)
}


class MarketIcon(unittest.TestCase):
    def test_local_icon(self):
        icon = json.loads((ROOT / "_manifest.json").read_text("utf-8"))["display"]["icon"]
        self.assertEqual(icon["type"], "local")
        path = ROOT / icon["value"]
        self.assertLessEqual(path.stat().st_size, 512 * 1024)
        with Image.open(path) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.width, image.height)
            image.verify()


class Response:
    def __init__(self, data, status=200):
        self.data, self.status = data, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def json(self, **kwargs):
        return self.data


class PublicLogs:
    def __init__(self):
        self.queries = []
        self.auth_count = 0
        self.status = 200
        self.hidden = False

    def post(self, url, **options):
        if url == logs.Client.TOKEN:
            self.auth_count += 1
            assert options["data"] == {"grant_type": "client_credentials"}
            return Response({"access_token": "dummy", "expires_in": 86400})
        assert url == logs.Client.ENDPOINT
        if self.status != 200:
            status, self.status = self.status, 200
            return Response({}, status)
        payload = options["json"]
        query = payload["query"]
        self.queries.append(query)
        if "worldData" in query:
            zone = {"name": "Ultimates", "encounters": [{"id": 9000, "name": "The Unending Coil of Bahamut"}]}
            return Response({"data": {"worldData": {"expansions": [{"zones": [zone]}]}}})
        name = payload["variables"]["player"]
        assert name not in query and set(payload["variables"]) == {"player", "server"}
        char = {"name": name, "id": 888, "hidden": self.hidden}
        for raw in re.findall(r"e([0-9]+):encounterRankings", query):
            i = int(raw)
            ranks, count = [], 0
            if i in SAMPLES:
                n, spec, dps, count = SAMPLES[i]
                ranks = [{"rankPercent": n, "spec": spec, "rDPS": dps},
                         {"rankPercent": 51, "spec": "Monk", "rDPS": dps + 100}]
            char["e" + raw] = {"ranks": ranks, "totalKills": count}
        return Response({"data": {"characterData": {"character": None if name == "Missing" else char}}})


class Adapter:
    """Use upstream SnowLuma methods. Only the transport and Host IPC are doubles."""
    def __init__(self):
        self.sl = sl_plugin.create_plugin()
        self.handlers = {e["name"]: e["metadata"]["handler_name"] for e in self.sl.get_components()
                         if e["type"] == "API" and e["metadata"].get("public")}
        self.sl._ensure_runtime_components = lambda: None
        state = ProfileState(SNOWLUMA_PROFILE)
        self.sl._action_service = QQActionService(LOGGER, self, state)
        self.sl._query_service = QQQueryService(self.sl._action_service, LOGGER)
        self.codec = QQInboundCodec(LOGGER, self.sl._query_service, state, lambda: self.sl.config)
        self.sent = []
        self.login = BOT
        self.early = None

    async def call(self, api_name, version="", **kwargs):
        assert version == "1" and api_name.startswith("maibot-team.snowluma-adapter.")
        name = api_name.removeprefix("maibot-team.snowluma-adapter.")
        handler = getattr(self.sl, self.handlers[name])
        return await handler(**kwargs)

    async def call_action(self, action, params):
        if action == "get_login_info":
            data = {"user_id": self.login}
        elif action == "send_msg":
            self.sent.append(params)
            data = {"message_id": 5000 + len(self.sent)}
            if self.early:
                await self.early()
        elif action == "get_msg":
            data = {**params, "group_id": GROUP, "message_type": "group", "message_seq": 15}
        elif action in ("get_group_member_info", "get_stranger_info"):
            data = {"nickname": "test"}
        else:
            raise AssertionError(action)
        return {"status": "ok", "retcode": 0, "data": data}


class Cases(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = plugin.create_plugin()
        self.adapter = Adapter()
        self.p._set_context(NS(api=self.adapter, paths=NS(data_dir=Path(self.tmp.name)), logger=LOGGER))
        cfg = self.p.build_default_config()
        cfg["plugin"]["cooldown"] = 0
        cfg["fflogs"].update(client_id="demo", client_secret="dummy")
        self.p.set_plugin_config(cfg)
        await self.p.on_load()
        self.addAsyncCleanup(self.p.on_unload)
        self.http = PublicLogs()
        self.client = self.p.commands.client
        self.client.session = self.http
        self.seq = 0

    async def message(self, text="/logs", sender=A, group=GROUP, at=None):
        self.seq += 1
        segments = [{"type": "text", "data": {"text": text}}]
        if at:
            segments.append({"type": "at", "data": {"qq": at}})
        event = {"message_id": self.seq, "sender": {"nickname": "测试"}, "group_name": "test",
                 "message_type": "group" if group else "private", "message": segments}
        if group:
            event["group_id"] = group
        return await self.adapter.codec.build_message_dict(event, BOT, sender, event["sender"])

    async def invoke(self, *args, **kwargs):
        before = len(self.adapter.sent)
        msg = await self.message(*args, **kwargs)
        self.assertEqual((await self.p.inbound(msg))["action"], "abort")
        await asyncio.gather(*self.p.tasks)
        self.assertEqual(len(self.adapter.sent), before + 1)
        return self.adapter.sent[-1]["message"][0]["data"]

    async def test_all_commands_and_isolation(self):
        self.assertIn("api.call", meta.capabilities_required)
        self.assertIn("插插你的罗格斯", (await self.invoke("/logs 帮助"))["text"])
        self.assertIn("已绑定", (await self.invoke("/logs 绑定 示例角色 银泪湖"))["text"])
        db = core.Bindings(Path(self.tmp.name))
        self.assertEqual(db.get(A), ("示例角色", "银泪湖"))
        mine = await self.invoke(group=None)
        self.assertEqual(self.adapter.sent[-1]["user_id"], A)
        other = await self.invoke("/logs ", B, at=A)
        self.assertEqual(self.adapter.sent[-1]["group_id"], GROUP)
        self.assertEqual(mine, other)
        data = base64.b64decode(other["file"].removeprefix("base64://"), validate=True)
        self.assertEqual(Image.open(io.BytesIO(data)).size, (1000, 1353))
        self.assertIn("用法", (await self.invoke("/logs 解绑 ", B, at=A))["text"])
        self.assertIn("用法", (await self.invoke("/logs @333333", B))["text"])
        self.assertIn("未找到", (await self.invoke("/logs 绑定 Missing 银泪湖"))["text"])
        self.assertEqual(db.get(A), ("示例角色", "银泪湖"))
        await self.invoke("/logs 解绑")
        self.assertIsNone(db.get(A))
        self.assertIn("对方", (await self.invoke("/logs ", B, at=A))["text"])

    async def assert_blocked(self, *args, **kwargs):
        before = len(self.adapter.sent)
        msg = await self.message(*args, **kwargs)
        self.assertEqual(await self.p.inbound(msg), plugin.STOP)
        self.assertFalse(self.p.tasks)
        self.assertEqual(len(self.adapter.sent), before)

    async def test_group_and_private_lists_are_independent(self):
        settings = self.p.config.plugin
        settings.groups = [GROUP]
        settings.private_users = [A]
        await self.invoke("/logs 帮助", B, "555555")
        await self.invoke("/logs 帮助", B, None)
        settings.all_groups = False
        await self.assert_blocked("/logs 帮助", A, "555555")
        await self.invoke("/logs 帮助", B, GROUP)
        await self.invoke("/logs 帮助", B, None)
        settings.private = False
        await self.assert_blocked("/logs 绑定 示例角色 银泪湖", B, None)
        await self.invoke("/logs 绑定 示例角色 银泪湖", A, None)
        await self.invoke("/logs ", B, GROUP, at=A)
        await self.assert_blocked("/logs 解绑", A, "555555")
        self.assertEqual(core.Bindings(Path(self.tmp.name)).get(A), ("示例角色", "银泪湖"))
        settings.all_groups = True
        await self.invoke("/logs 帮助", A, "555555")
        await self.assert_blocked("/logs 帮助", B, None)
        settings.private = True
        await self.invoke("/logs 帮助", B, None)
        self.assertEqual((settings.groups, settings.private_users), ([GROUP], [A]))

    async def test_closed_empty_lists_after_config_reload(self):
        cfg = self.p.config.model_dump()
        cfg["plugin"].update(all_groups=False, private=False)
        self.p.set_plugin_config(cfg)
        await self.p.on_config_update("self", cfg, "1.1.0")
        for group in (GROUP, None):
            for text in ("/logs", "/logs 帮助", "/logs 绑定 示例角色 银泪湖", "/logs 解绑"):
                await self.assert_blocked(text, A, group)
        self.assertFalse(self.p.cooldowns)
        self.assertEqual(await self.p.inbound(await self.message("正常聊天")), plugin.PASS)
        cfg["plugin"]["private_users"] = [B]
        self.p.set_plugin_config(cfg)
        await self.p.on_config_update("self", cfg, "1.1.0")
        msg = await self.message("/logs 帮助", B, None)
        msg["message_info"].setdefault("additional_config", {})["identity_original_user_id"] = A
        self.assertEqual(await self.p.inbound(msg), plugin.STOP)
        self.assertFalse(self.p.tasks)
        await self.invoke("/logs 帮助", B, None)

    def test_old_config_preserves_scope(self):
        from src.plugin_runtime.runner.runner_main import PluginRunner
        runner = PluginRunner.__new__(PluginRunner)
        for groups in ([], [GROUP]):
            for private in (False, True):
                old = {"plugin": {"config_version": "1.0.0", "groups": groups, "private": private,
                                  "cooldown": 17}, "fflogs": {"client_id": "example", "client_secret": "dummy"}}
                result = runner._normalize_plugin_config(
                    self.p, old, default_config=self.p.build_default_config(), suppress_errors=False)
                self.assertTrue(result.should_persist)
                new = result.normalized_config
                self.assertEqual(new["fflogs"]["client_secret"], "dummy")
                opts = new["plugin"]
                self.assertEqual(opts["config_version"], "1.2.0")
                self.assertEqual(opts["cooldown"], 17)
                self.assertEqual((opts["all_groups"], opts["groups"]), (not groups, groups))
                self.assertEqual((opts["private"], opts["private_users"]), (private, []))
                opts["all_groups"] = True
                self.assertEqual(self.p.normalize_plugin_config(new), (new, False))

    def test_settings_page(self):
        sections = self.p.build_config_schema()["sections"]
        for section in sections.values():
            self.assertRegex(section["title"], "[一-龥]")
            for field in section["fields"].values():
                self.assertRegex(field["label"], "[一-龥]")
                for key in ("label", "hint", "description"):
                    self.assertNotRegex((field[key] or "").replace("QQ", ""), "[a-zA-Z_]")
        fields = sections["plugin"]["fields"]
        for key, label in (("all_groups", "开放所有群聊"), ("private", "开放所有私聊")):
            self.assertEqual(fields[key]["label"], label)
            self.assertEqual(fields[key]["ui_type"], "switch")
            self.assertTrue(fields[key]["default"])
        for key in ("groups", "private_users"):
            self.assertEqual(fields[key]["default"], [])
            self.assertEqual(fields[key]["item_type"], "string")
        self.assertEqual(sections["fflogs"]["fields"]["client_secret"]["ui_type"], "password")

    async def test_direct_echo_and_duplicate(self):
        echo = await self.message("", BOT)
        echo["raw_message"] = [{"type": "image", "data": ""}]
        echo["message_id"] = "5001"
        observed = []
        async def early():
            observed.append(await self.p.inbound(echo))
        self.adapter.early = early
        result = await self.invoke("/logs 示例角色 银泪湖")
        self.assertTrue(result["file"].startswith("base64://"))
        self.assertEqual(observed, [plugin.STOP])
        self.assertEqual(await self.p.inbound(echo), plugin.STOP)
        echo["message_id"] = "unrelated"
        self.assertEqual(await self.p.inbound(echo), plugin.PASS)
        msg = await self.message("/logs 帮助")
        await self.p.inbound(msg)
        await self.p.inbound(msg)
        await asyncio.gather(*self.p.tasks)
        self.assertEqual(len(self.adapter.sent), 2)

    async def test_host_stops_before_preprocessing(self):
        from src.chat.message_receive.bot import ChatBot
        from src.plugin_runtime.host.hook_dispatcher import HookDispatchResult
        from src.plugin_runtime.host.message_utils import PluginMessageUtils

        hooks = []
        async def invoke_hook(name, **kwargs):
            hooks.append(name)
            action = await self.p.inbound(**kwargs)
            return HookDispatchResult(hook_name=name, kwargs=kwargs,
                                      aborted=action["action"] == "abort", stopped_by="logs_inbound")
        bot = ChatBot.__new__(ChatBot)
        bot._get_runtime_manager = lambda: NS(invoke_hook=invoke_hook)
        event = await self.message("/logs 示例角色 银泪湖")
        message = PluginMessageUtils._build_session_message_from_dict(event)
        with patch.object(type(message), "process", new_callable=AsyncMock) as process:
            await bot._receive_message(message)
            await asyncio.gather(*self.p.tasks)
            process.assert_not_awaited()
        self.assertEqual(hooks, ["chat.receive.before_process"])
        self.assertEqual(self.adapter.sent[0]["message"][0]["type"], "image")

    async def test_noncommands_and_cooldown(self):
        for text in ("测试", "/logsx", "有人用 /logs 吗"):
            self.assertEqual(await self.p.inbound(await self.message(text)), plugin.PASS)
        msg = await self.message()
        msg["platform"] = "other"
        self.assertEqual(await self.p.inbound(msg), plugin.PASS)
        self.p.config.plugin.cooldown = 10
        await self.invoke("/logs 帮助")
        self.assertEqual(await self.p.inbound(await self.message("/logs 帮助")), plugin.STOP)
        self.assertFalse(self.p.tasks)
        self.adapter.login = B
        with self.assertRaises(RuntimeError):
            await self.p._send(core.parse(await self.message()), "bad route")

    async def test_cross_expansion_and_mock_card(self):
        card = await self.client.fetch("示例角色", "银泪湖")
        self.assertFalse(card.incomplete)
        self.assertEqual(len(card.ultimate), 7)
        self.assertEqual(card.ultimate[-1].score, 99)
        self.assertEqual(card.savage[0].rdps, 32186)
        self.assertEqual(card.savage[0].job, "Samurai")
        query = "\n".join(self.http.queries)
        self.assertIn("encounterID:9000,difficulty:100,metric:rdps,timeframe:Historical, partition:-1", query)
        self.assertIn("encounterID:101,difficulty:101,metric:rdps,timeframe:Historical)", query)
        if os.getenv("WRITE_SAMPLE"):
            Path(os.environ["WRITE_SAMPLE"]).write_bytes(draw.render(card, sample=True))

    async def test_source_on_complete_and_partial_cards(self):
        self.assertEqual(draw.REPOSITORY, "neal240/chacha-fflogs")
        card = await self.client.fetch("示例角色", "银泪湖")
        first = logs.replace(card.savage[0], partial=True)
        partial = logs.replace(card, savage=(first, *card.savage[1:]))
        for item in (card, partial):
            with patch.object(draw.ImageDraw.ImageDraw, "text", autospec=True) as output:
                draw.render(item)
            calls = [call.args for call in output.call_args_list if draw.REPOSITORY in call.args[2]]
            self.assertEqual(len(calls), 1)
            self.assertGreater(calls[0][1][0], 590)
            self.assertGreater(calls[0][1][1], 1270)

    async def test_singleflight_and_cache(self):
        async def query():
            return await self.p.commands.picture("示例角色", "银泪湖")
        a, b = await asyncio.gather(query(), query())
        self.assertIs(a, b)
        self.assertIs(a, await query())
        self.assertEqual(len(self.http.queries), 3)
        self.assertEqual(self.http.auth_count, 1)

    def test_five_minute_limit_and_upgrade(self):
        fields = self.p.build_config_schema()["sections"]["plugin"]["fields"]
        self.assertEqual(fields["cache_seconds"]["max"], 300)
        self.assertEqual(fields["cache_seconds"]["default"], 300)
        for old, expected in ((0, 0), (30, 30), (300, 300), (1800, 300)):
            raw = {"plugin": {"config_version": "1.1.0", "cache_seconds": old,
                              "all_groups": False, "private": False, "private_users": [A]}}
            new, _ = self.p.normalize_plugin_config(raw)
            self.assertEqual(new["plugin"]["cache_seconds"], expected)
            self.assertFalse(new["plugin"]["all_groups"])
            self.assertEqual(new["plugin"]["private_users"], [A])
            self.assertEqual(core.Commands(None, None, old).ttl, expected)

    async def test_idle_expiry_without_another_query(self):
        commands = self.p.commands
        commands.ttl = 0.05
        with patch.object(self.client, "fetch", return_value=NS(incomplete=False)) as fetch, \
                patch.object(core, "render", return_value=b"png"):
            await commands.picture("A", "银泪湖")
            timer, _ = next(iter(commands.cache.values()))
            await commands.picture("A", "银泪湖")
            self.assertIs(timer, next(iter(commands.cache.values()))[0])
            self.assertEqual(fetch.await_count, 1)
            await asyncio.sleep(0.12)
            self.assertFalse(commands.cache)
            commands.ttl = 0
            await commands.picture("A", "银泪湖")
            self.assertEqual(fetch.await_count, 2)
            self.assertFalse(commands.cache)

    async def test_eviction_and_unload_cancel_timers(self):
        commands = self.p.commands
        with patch.object(self.client, "fetch", return_value=NS(incomplete=False)), \
                patch.object(core, "render", return_value=b"png"):
            await commands.picture("A", "银泪湖")
            timer, _ = next(iter(commands.cache.values()))
            self.assertLessEqual(timer.when() - asyncio.get_running_loop().time(), 300)
            for i in range(48):
                await commands.picture(str(i), "银泪湖")
            self.assertEqual(len(commands.cache), 48)
            self.assertTrue(timer.cancelled())
            remaining = [handle for handle, _ in commands.cache.values()]
            await commands.close()
            self.assertFalse(commands.cache)
            self.assertTrue(all(handle.cancelled() for handle in remaining))

    async def test_hidden_missing_unauthorized_rate_limit(self):
        self.http.status = 401
        self.http.hidden = True
        self.assertIn("隐藏", (await self.invoke("/logs 绑定 示例角色 银泪湖"))["text"])
        self.assertEqual(self.http.auth_count, 2)
        self.assertIsNone(self.p.commands.bindings.get(A))
        self.http.hidden = False
        self.assertIn("银泪湖", (await self.invoke("/logs Missing 银泪胡"))["text"])
        self.http.status = 429
        self.assertIn("限流", (await self.invoke("/logs 示例角色 银泪湖"))["text"])
        self.client.client_id = ""
        with self.assertRaisesRegex(logs.QueryError, "尚未配置"):
            await self.client._token()


    def review_host(self, visual=True):
        """Exercise real SDK capability signatures and Host document/Hook payloads offline."""
        from maibot_sdk.capabilities.chat import ChatCapability
        from maibot_sdk.capabilities.maisaka import MaisakaCapability
        from maibot_sdk.capabilities.send import SendCapability
        from src.chat.replyer.document_generator import DocumentReplyGenerator
        from src.plugin_runtime.host.hook_dispatcher import HookDispatchResult
        from src.plugin_runtime.hook_payloads import serialize_prompt_items

        self.calls, self.requests = [], []
        self.response = {"success": True, "text": "示例角色的武士打得挺漂亮。"}

        async def invoke_hook(name, **kwargs):
            self.assertEqual(name, "maisaka.replyer.before_model_request")
            result = await self.p.review_image(**kwargs)
            return HookDispatchResult(hook_name=name, kwargs=result.get("modified_kwargs", kwargs))

        async def call(name, **args):
            self.calls.append((name, args))
            if name == "chat.open_session":
                return {"success": True, "stream_id": "room"}
            if name == "maisaka.context.append":
                from src.plugin_runtime.capabilities.core import RuntimeCoreCapabilityMixin
                from src.chat.heart_flow.heartflow_manager import heartflow_manager
                stream = NS(group_id=self.calls[0][1]["group_id"], group_name="测试群",
                            platform="qq", account_id=BOT, scope="")
                runtime = NS(chat_stream=stream, _chat_history=[])
                with patch.object(heartflow_manager, "get_or_create_heartflow_chat",
                                  new=AsyncMock(return_value=runtime)):
                    return await RuntimeCoreCapabilityMixin._cap_maisaka_context_append(
                        None, pid, name, args)
            if name == "maisaka.reply.generate":
                doc = DocumentReplyGenerator.__new__(DocumentReplyGenerator)
                doc.request_type = "plugin.replyer"
                doc._get_runtime_manager = lambda: NS(invoke_hook=invoke_hook)
                doc._load_prompt = lambda key, **data: data.get("chat_anlyze", "保持简短。")
                doc._build_personality_prompt = lambda: "麦麦"
                doc._select_reply_style = lambda: "短句"
                reply_args = {"chat_anlyze": args["reference"], "reply_style": "长回复",
                              "_plugin_reply_prompt": args["format_instruction"]}
                items = doc._build_request_messages([], None, "", reply_tool_args=reply_args,
                                                    reply_requirements=args["format_instruction"])
                actual = await doc._invoke_before_model_request_hook(
                    request_messages=items, session_id=args["stream_id"], active_task_name="replyer",
                    active_model_name=None, model_info=NS(visual=visual, name="test"),
                    attempt=1, retry_count=0, reply_message=None, reply_reason="",
                    selected_expression_ids=[], reply_tool_args=reply_args, prompt_profile="document")
                self.requests.append(serialize_prompt_items(actual))
                return self.response
            if name in ("send.hybrid", "send.text"):
                return {"sent": True, "message_id": str(9000 + len(self.calls))}
            raise AssertionError(name)

        ctx = self.p.ctx
        ctx.call_capability = call
        ctx.chat = ChatCapability(ctx)
        ctx.maisaka = MaisakaCapability(ctx)
        ctx.send = SendCapability(ctx)

    async def dispatch_review(self, text, at=None, group=GROUP, tail=""):
        msg = await self.message(text, A, group, at)
        msg["session_id"] = "room"
        if tail:
            msg["raw_message"].append({"type": "text", "data": tail})
        self.assertEqual(await self.p.inbound(msg), plugin.STOP)
        await asyncio.gather(*self.p.tasks)
        return msg

    async def test_review_mention_and_native_history(self):
        self.review_host()
        self.p.commands.bindings.set(B, ("示例角色", "银泪湖"))
        await self.invoke("/logs ", A, at=B)
        self.assertFalse(self.calls)
        msg = await self.dispatch_review("/logs 锐评一下", B, tail="的logs")
        self.assertEqual([n for n, _ in self.calls], [
            "chat.open_session", "maisaka.context.append", "maisaka.reply.generate", "send.hybrid"])
        self.assertEqual(self.calls[1][1]["message_id"], str(msg["message_id"]))
        self.assertTrue(self.calls[1][1]["replyable"])
        args = self.calls[3][1]
        self.assertTrue(args["sync_to_maisaka_history"])
        self.assertEqual(args["maisaka_source_kind"], "guided_reply")
        self.assertEqual(args["stream_id"], "room")
        self.assertEqual(args["processed_plain_text"], self.response["text"])
        self.assertEqual(len(self.http.queries), 3)
        self.assertEqual(self.requests[0][1]["parts"][-1]["image_base64"], args["segments"][1]["content"])
        self.assertIn("150～300", self.requests[0][0]["parts"][-1]["text"])
        self.assertIn("武士", self.calls[2][1]["reference"])
        self.assertIn("32186", self.calls[2][1]["reference"])
        self.assertFalse(self.p.reviews.images)
        self.assertFalse(self.p.reviews.active)
        await self.dispatch_review("/logs 锐评", B)
        self.assertEqual(len(self.calls), 4)
        self.assertIn("稍后", self.adapter.sent[-1]["message"][0]["data"]["text"])

    async def test_private_text_only_review_custom_style(self):
        self.review_host(visual=False)
        self.p.commands.bindings.set(A, ("示例角色", "银泪湖"))
        cfg = self.p.config.review
        cfg.send_card, cfg.prompt, cfg.min_chars = False, "多聊职业变化", 180
        await self.dispatch_review("/logs 锐评我", group=None)
        self.assertEqual([n for n, _ in self.calls], [
            "chat.open_session", "maisaka.context.append", "maisaka.reply.generate", "send.text"])
        self.assertEqual(self.calls[0][1]["user_id"], A)
        self.assertIn("多聊职业变化", self.calls[2][1]["format_instruction"])
        self.assertIn("180～300", self.calls[2][1]["format_instruction"])
        self.assertFalse(any(p["type"] == "image" for it in self.requests[0] for p in it["parts"]))

    async def test_planner_tool_route_target_and_replay(self):
        self.review_host()
        tool = next(c for c in self.p.get_components() if c["name"] == "fflogs_review")
        self.assertEqual(tool["type"], "TOOL")
        self.p.commands.bindings.set(B, ("示例角色", "银泪湖"))
        msg = await self.message("麦麦，你觉得这人的 logs 怎么样", A, GROUP, B)
        msg["session_id"] = "room"
        self.assertEqual(await self.p.inbound(msg), plugin.PASS)
        args = dict(stream_id="room", msg_id=msg["message_id"], group_id=GROUP, platform="qq")
        for change in ({"group_id": "777777"}, {"stream_id": "elsewhere"}, {"msg_id": "wrong"},
                       {"player": "别人", "server": "银泪湖"}):
            self.assertFalse((await self.p.review_tool(**{**args, **change}))["success"])
        self.p.config.review.planner = False
        self.assertFalse((await self.p.review_tool(**args))["success"])
        self.p.config.review.planner = True
        result = await self.p.review_tool(**args)
        self.assertTrue(result["stop_after_execution"])
        self.assertFalse((await self.p.review_tool(**args))["success"])
        await asyncio.gather(*self.p.tasks)
        self.assertEqual([n for n, _ in self.calls], ["maisaka.reply.generate", "send.hybrid"])
        self.assertIn("示例角色", self.calls[0][1]["reference"])
        self.assertEqual(self.calls[-1][1]["stream_id"], "room")

    async def test_planner_natural_named_character_and_private_sender(self):
        from src.plugin_runtime.component_query import ComponentQueryService
        self.review_host()
        self.p.config.review.cooldown = 0
        self.p.commands.bindings.set(A, ("示例角色", "银泪湖"))
        for text, extra in (("帮我锐评下自己的 logs", {}),
                            ("评价一下第二角色 银泪湖的战绩", {"player": "第二角色", "server": "银泪湖"})):
            msg = await self.message(text, A, None)
            msg["session_id"] = "room"
            self.assertEqual(await self.p.inbound(msg), plugin.PASS)
            invocation = NS(arguments={"msg_id": msg["message_id"], **extra})
            context = NS(stream_id="room", session_id="room", platform="qq", user_id=A, group_id="", metadata={})
            payload = ComponentQueryService._build_tool_invocation_payload(invocation, context)
            result = await self.p.review_tool(**payload)
            self.assertTrue(result["stop_after_execution"])
            await asyncio.gather(*self.p.tasks)
            self.assertIn(extra.get("player", "示例角色"), self.calls[-2][1]["reference"])
        self.assertNotIn("maisaka.context.append", [n for n, _ in self.calls])

    async def test_empty_planner_payload_only_for_unique_explicit_request(self):
        from src.plugin_runtime.component_query import ComponentQueryService
        self.review_host()
        ctx = NS(stream_id="room", session_id="room", platform="qq", user_id=A, group_id="", metadata={})
        args = ComponentQueryService._build_tool_invocation_payload(NS(arguments={}), ctx)
        msg = await self.message("锐评一下 Alice好耶 银泪湖", A, None)
        msg["session_id"] = "room"
        await self.p.inbound(msg)
        self.assertFalse((await self.p.review_tool(**{**args, "stream_id": "other", "chat_id": "other"}))["success"])
        self.assertFalse((await self.p.review_tool(**args, msg_id="wrong"))["success"])
        self.assertFalse((await self.p.review_tool(**args, player="别人", server="银泪湖"))["success"])
        self.assertTrue((await self.p.review_tool(**args))["stop_after_execution"])
        await asyncio.gather(*self.p.tasks)
        self.assertIn("Alice好耶", self.calls[0][1]["reference"])
        self.assertFalse((await self.p.review_tool(**args))["success"])
        for name in ("甲", "乙"):
            other = await self.message(f"锐评一下 {name} 银泪湖", A, None)
            other["session_id"] = "room"
            await self.p.inbound(other)
        self.p.reviews.cooldowns.clear()
        self.assertFalse((await self.p.review_tool(**args))["success"])
        self.assertTrue((await self.p.review_tool(**args, msg_id=other["message_id"]))["success"])
        await asyncio.gather(*self.p.tasks)
        self.assertIn("乙", self.calls[-2][1]["reference"])

    async def test_save_while_generating_and_snowluma_hybrid(self):
        from src.plugin_runtime.capabilities.core import RuntimeCoreCapabilityMixin
        from src.plugin_runtime.host.message_utils import PluginMessageUtils
        from src.services import send_service
        from sl.codecs.outbound.message_codec import QQOutboundCodec
        self.review_host()
        original_call = self.p.ctx.call_capability
        started, resume = asyncio.Event(), asyncio.Event()

        async def pause(name, **args):
            if name == "maisaka.reply.generate":
                started.set()
                await resume.wait()
            return await original_call(name, **args)

        self.p.ctx.call_capability = pause
        msg = await self.message("/logs 锐评一下 Alice好耶 银泪湖", A, None)
        msg["session_id"] = "room"
        self.assertEqual(await self.p.inbound(msg), plugin.STOP)
        await asyncio.wait_for(started.wait(), 5)
        self.assertEqual([n for n, _ in self.calls], ["chat.open_session", "maisaka.context.append"])
        cfg = self.p.config.model_dump()
        cfg["review"].update(min_chars=20, max_chars=100)
        self.p.set_plugin_config(cfg)
        await self.p.on_config_update("self", cfg, "1.2.0")
        self.assertTrue(self.p.reviews.images)
        resume.set()
        await asyncio.gather(*self.p.tasks)
        self.assertIn("150～300", self.requests[0][0]["parts"][-1]["text"])
        self.assertEqual(self.p.config.review.max_chars, 100)
        self.assertEqual(self.calls[-1][0], "send.hybrid")
        args = self.calls[-1][1]
        delivered = NS(platform_message_id="9001", post_delivery_errors=[])
        with patch.object(send_service, "custom_reply_set_to_stream_with_message",
                          new=AsyncMock(return_value=delivered)) as send:
            result = await RuntimeCoreCapabilityMixin._cap_send_hybrid(
                RuntimeCoreCapabilityMixin(), pid, "send.hybrid", args)
            self.assertTrue(result["sent"])
            sequence = send.await_args.kwargs["reply_set"]
        raw = PluginMessageUtils._message_sequence_to_dict(sequence)
        codec = QQOutboundCodec(ProfileState(SNOWLUMA_PROFILE))
        for route in ({"user_id": A}, {"group_id": GROUP}):
            actions = codec.build_outbound_actions({"raw_message": raw}, route)
            self.assertEqual(len(actions), 1)
            segments = actions[0][1]["message"]
            self.assertEqual([s["type"] for s in segments], ["text", "image"])
            self.assertEqual(segments[0]["data"]["text"].strip(), self.response["text"])
            self.assertEqual(segments[1]["data"]["file"], "base64://" + args["segments"][1]["content"])

    async def test_review_no_records_or_binding(self):
        self.review_host()
        await self.dispatch_review("/logs 锐评我")
        self.assertIn("绑定", self.adapter.sent[-1]["message"][0]["data"]["text"])
        with patch.object(self.client, "fetch", return_value=logs.Card("示例角色", "银泪湖", "重量级", (), ())):
            await self.dispatch_review("/logs 锐评 示例角色 银泪湖")
        self.assertIn("公开战绩", self.adapter.sent[-1]["message"][0]["data"]["text"])
        self.assertFalse(self.calls)

    async def test_review_reload_and_allowed_sessions(self):
        self.review_host()
        cfg = self.p.config.model_dump()
        cfg.pop("review")
        cfg["plugin"].update(config_version="1.1.1", all_groups=False, groups=[GROUP], private=False)
        self.p.set_plugin_config(cfg)
        self.assertTrue(self.p.config.review.allow_review)
        self.assertTrue(self.p.config.review.planner)
        self.assertEqual(self.p.config.review.cooldown, 60)
        await self.dispatch_review("/logs 锐评 示例角色 银泪湖", group=None)
        self.assertFalse(self.http.queries)
        natural = await self.message("锐评我的logs")
        natural["session_id"] = "room"
        await self.p.inbound(natural)
        self.assertTrue(self.p.reviews.sources)
        await self.p.on_unload()
        self.assertFalse(self.p.reviews.sources)

    async def test_review_access_and_syntax(self):
        self.review_host()
        await self.dispatch_review("/logs 锐评 @444444")
        await self.dispatch_review("/logs 锐评", B, group=None)
        self.p.config.review.allow_review = False
        await self.dispatch_review("/logs 锐评 示例角色 银泪湖")
        self.p.config.review.allow_review = True
        self.p.config.plugin.all_groups = False
        await self.dispatch_review("/logs 锐评 示例角色 银泪湖")
        natural = await self.message("锐评我的logs")
        natural["session_id"] = "room"
        await self.p.inbound(natural)
        self.assertFalse(self.p.reviews.sources)
        self.assertFalse(self.calls)
        self.assertFalse(self.http.queries)
        self.p.config.plugin.groups = [GROUP]
        self.response = {"success": False}
        await self.dispatch_review("/logs 锐评 示例角色 银泪湖")
        self.assertEqual([n for n, _ in self.calls][-1], "maisaka.reply.generate")
        self.assertFalse(any(n.startswith("send.") for n, _ in self.calls))
        self.assertFalse(self.p.reviews.images)
        self.assertFalse(self.p.reviews.active)
        self.assertIn("没完成", self.adapter.sent[-1]["message"][0]["data"]["text"])

    async def test_only_matching_document_gets_the_image(self):
        self.p.reviews.images["room", "a"] = "image"
        args = {"chat_anlyze": "a", "_replyer_prompt_profile": "document"}
        kwargs = {"session_id": "room", "selected_model_visual": True, "request_type": "plugin.replyer",
                  "items": [{"item_type": "UserMessageItem", "parts": []}], "reply_tool_args": args}
        for change in ({"session_id": "other"}, {"request_type": "replyer"},
                       {"reply_tool_args": {**args, "chat_anlyze": "b"}}):
            self.assertEqual(await self.p.review_image(**{**kwargs, **change}), plugin.PASS)
        self.assertFalse(kwargs["items"][0]["parts"])

    def test_incomplete_and_zero(self):
        duty = self.client.ultimate[-1]
        r = logs.best_record(duty, {"e1073": {"ranks": [{"rankPercent": 0, "spec": "Samurai", "rDPS": 0}]}})
        self.assertTrue(r.partial)
        self.assertEqual(r.score, 0)
        self.assertIsNone(r.kills)
        for job_id, label in draw.JOBS.values():
            self.assertIsNotNone(draw.tile(62000 + job_id, False), label)
        for d in self.client.savage + self.client.ultimate:
            self.assertIsNotNone(draw.tile(d.image, True))

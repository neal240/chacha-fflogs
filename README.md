# 插插你的罗格斯

在 QQ 群或私聊发一句 `/logs 角色名 服务器`，麦麦就会通过 SnowLuma 回一张 **FF14 国服战绩卡**。当期零式和历代绝本放在同一张图里，每场战斗只列最高分的职业、Best %、对应的 rDPS 和击杀次数。

[下载安装包](https://github.com/neal240/chacha-fflogs/releases/latest) · [安装与配置](#安装与配置) · [反馈问题](https://github.com/neal240/chacha-fflogs/issues)

<img src="https://raw.githubusercontent.com/neal240/chacha-fflogs/main/design/preview.png" width="480" alt="模拟战绩卡，展示阿卡狄亚重量级零式和七个绝本的职业、分数、rDPS 与击杀次数">

## 在 QQ 里怎么查

把下面的「示例角色」和「银泪湖」换成自己的角色名和服务器名。只想查一次，直接发第一条就行。

| 指令 | 用途 |
| --- | --- |
| `/logs 示例角色 银泪湖` | 查指定角色，不改变自己的绑定 |
| `/logs 绑定 示例角色 银泪湖` | 检查角色是否公开，设置或更换自己的默认角色 |
| `/logs` | 查自己的默认角色 |
| `/logs @群友` | 查群友的默认角色，请用 QQ 的 @ 功能选人 |
| `/logs 解绑` | 删除自己的绑定 |
| `/logs 帮助` | 查看指令 |

**私聊绑定，群里也能用。** 用同一个 QQ 私聊机器人发 `/logs 绑定 示例角色 银泪湖`，收到成功提示后，回群发 `/logs` 就能出图。绑定成功后可以立刻查。

> 同一麦麦实例的私聊和各个已开放的群共用绑定。即使你在私聊绑定，群友也能通过 @ 查到你的默认角色。想保留角色和 QQ 之间的隐私，可以只在私聊按角色名查询，不绑定。

每个 QQ 只保存一个默认角色，再次绑定就会替换。插件从消息读取发送者的 QQ 号，无需手填，也不能替别人绑定或解绑。绑定仅代表查询偏好，不验证游戏账号归属。

## 安装与配置

需要已能收发 QQ 消息的麦麦和 [SnowLuma 适配器](https://github.com/Mai-with-u/MaiBot-SnowLuma-Adapter)。战绩卡在本地绘制，字体和游戏图标随包提供，无需浏览器、模型或额外的 QQ 连接。

### 1. 安装插件

在 [GitHub Releases](https://github.com/neal240/chacha-fflogs/releases/latest) 的 Assets 中下载 `chacha-fflogs-版本号.zip`。打开麦麦 WebUI 的插件管理，选择 ZIP 安装，按提示重启。手动安装时，把压缩包解到实例的独立插件目录，确保打开该目录就能看到 `_manifest.json` 和 `plugin.py`。

线上部署使用 MaiBot 1.4.11、maibot-plugin-sdk 2.24.0 和 SnowLuma 适配器 1.1.9。另用适配器 1.3.3 做过本地模拟收发测试。Python 依赖为 `Pillow>=12.3.0` 和 `aiohttp>=3.14.3`，已在插件清单中声明。

### 2. 创建 FF Logs 客户端

登录 [FF Logs 客户端管理](https://www.fflogs.com/api/clients/)，在 **V2** 区域点 **Create a Client**。每个机器人实例只需配置一次，群友无需申请。

| 表单项 | 怎么填 |
| --- | --- |
| 应用名称 | 自定，例如「插插你的罗格斯」 |
| Redirect URLs | `https://localhost/` |
| Public Client | 保持不勾选 |

创建后立即保存 **Client ID** 和 **Client Secret**，密钥只显示一次。插件使用 [FF Logs 公开 API](https://www.fflogs.com/api/docs)，无需接收网页回调或让玩家授权登录。V1 密钥不能用于这里。

### 3. 填入凭据并试查

在 WebUI 打开「插插你的罗格斯」的插件设置，找到「战绩网站设置」，将 Client ID 填入「客户端编号」，Client Secret 填入「客户端密钥」，保存后重载插件。先私聊机器人发送 `/logs 帮助` 确认指令能送达，再用有公开记录的角色试查战绩卡。

也可以给麦麦进程设置 `FFLOGS_CLIENT_ID` 和 `FFLOGS_CLIENT_SECRET`，非空环境变量优先。WebUI 填写的凭据保存在插件目录的 `config.toml`，请限制读取权限。分发插件时请分享 Release 链接，避免打包自己的安装目录。

### 控制哪些群和私聊可以用

在「查询范围与频率」里，**开放所有群聊** 和 **开放所有私聊** 分别控制两种会话。群聊按群号判断，私聊按发送者的 QQ 号判断。两份名单互不影响，适用于查询、绑定、解绑和帮助等全部 `/logs` 指令。

| 想开放的范围 | 对应开关 | 对应白名单 |
| --- | --- | --- |
| 所有已接入的群聊或私聊 | 开启 | 忽略名单，保留已填内容 |
| 只允许指定群或指定联系人 | 关闭 | 点「添加项目」，每项填一个群号或 QQ 号 |
| 完全禁用该类会话 | 关闭 | 清空名单 |

例如，只想让固定队所在的群和自己私聊使用，就关闭两个开关，在「允许使用的群号」填固定队群号，在「允许私聊的 QQ 号」填自己的 QQ 号，点「保存」。未开放的会话中，插件会静默拦截指令，不查询、不回复。私聊白名单不影响已开放群内的 @ 查询。

从 v0.1.0 或 v0.1.1 升级时，已有群号列表会自动切换为白名单模式，原来未填群号则继续开放全部群聊。原私聊开关保持不变，私聊白名单初始为空。

### 配置项

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `plugin.enabled` | `true` | 启用插件 |
| `plugin.all_groups` | `true` | 开放所有群聊。关闭后仅允许群聊白名单 |
| `plugin.groups` | `[]` | 群聊白名单，填写群号，例如 `["123456789"]` |
| `plugin.private` | `true` | 开放所有私聊。关闭后仅允许私聊白名单 |
| `plugin.private_users` | `[]` | 私聊白名单，填写 QQ 号，例如 `["987654321"]` |
| `plugin.cooldown` | `5` | 同一 QQ 同类指令的冷却秒数，范围 0–120。解绑不受限 |
| `plugin.cache_seconds` | `300` | 战绩卡保留时间，范围 0–300 秒。填 0 关闭缓存，旧配置超过 300 秒会自动调至 300 秒 |
| `fflogs.savage_partition` | `0` | 零式排名分区。0 由 FF Logs 选择最新分区，正整数指定分区编号 |

升级前请备份 `config.toml`、自定义素材和实例的 `data/plugins/com.neal240.fflogs/` 目录。覆盖安装后检查凭据和群设置，确认插件 ID 仍为 `com.neal240.fflogs`。

## 战绩卡怎么看

- **当期零式** 默认展示阿卡狄亚重量级 M9S 至 M12S，M12S 前后半分开计分。使用所选排名分区的历史 rDPS 百分位。
- **历代绝本** 从 FF Logs 目录补全同一绝本在不同版本的战斗编号，跨分区取历史最高百分位。击杀次数按不同战斗编号的 `totalKills` 合计。
- **Best %** 显示最高百分位的整数部分。职业和 rDPS 来自取得该分数的记录。零式均分使用有排名条目的原始百分位，保留一位小数。
- **绝本记录** 统计有公开排名或击杀的绝本数。缺少记录不按零分计算。带 `*` 的条目只拿到了部分数据，整张卡不会缓存。

## 数据与聊天上下文

绑定只在实例的 `data/plugins/com.neal240.fflogs/bindings.sqlite3` 保存 QQ 号、角色名和服务器。向 FF Logs 查角色时不会发送 QQ 号或群号。战绩卡只存于内存，最多保留 48 张，超出时先移除最早生成的图片。每张卡从生成起最多保留 5 分钟，到期自动清除，即使无人查询也会生效。重复查询不延长保留时间，同一角色的并发查询会合并。

插件在 `chat.receive.before_process` 阶段拦截识别到的指令，通过 SnowLuma 直接发送图片和文字提示。正常运行时，原指令与原回复不会进入麦麦的对话上下文。插件只申请 `api.call` 权限，不调用模型或写入麦麦记忆。

建议在 SnowLuma 调试设置中开启 `ignore_self_message`，防止超时或重启后的自身消息回流。此项影响整个适配器，插件不会自动修改。QQ 内仍保留聊天记录，截图、引用或转发可能作为新消息进入麦麦。插件停用、宿主故障或其他插件独立采集时，也无法保证隔离。

## 常见问题

| 现象 | 怎么排查 |
| --- | --- |
| 发了指令没反应 | 先试私聊 `/logs 帮助`，检查插件和 SnowLuma 是否启用、是否允许当前群或私聊。冷却期间重复查询会被静默忽略 |
| 能看帮助，但提示授权失败 | 检查 V2 凭据、环境变量和服务器到 `www.fflogs.com` 的 HTTPS 连接。如遇限流，稍后再试 |
| 查不到角色或缺少成绩 | 核对角色名与服务器，确认国服 FF Logs 页面有公开记录。刚上传的战绩可等缓存过期再查 |
| 群里查不到绑定 | 确认绑定和查询使用同一个 QQ、同一个麦麦实例。查别人时请从 QQ 选择群成员，手打昵称无效 |
| 日志提示「回执未确认」 | 检查 SnowLuma 登录账号及 `adapter.snowluma.system.get_login_info`、`adapter.snowluma.message.send_msg` 两个接口。插件不会自动重发，避免重复刷屏 |

仍有问题请[提交 Issue](https://github.com/neal240/chacha-fflogs/issues)，附上麦麦、适配器和插件版本、复现步骤及脱敏日志。请隐去密钥、QQ 号、群号和角色信息。

<details>
<summary>更新副本、打包与测试</summary>

新团本开放后，可将随包的 `raids.json` 复制到实例的 `data/plugins/com.neal240.fflogs/raids.json`，修改后重载。每行依次填写简称、中文名、游戏图片编号、FF Logs 战斗编号列表。绝本额外填写英文名以匹配历史战斗。新图放在 `design/assets/` 下并以游戏编号命名，缺图时保留文字。

在源码根目录执行 `python build.py`，上一级目录将生成 `chacha-fflogs-版本号.zip`。脚本只打包指定的运行文件、说明、字体和图标。

测试使用 MaiBot 1.4.11、maibot-plugin-sdk 2.24.0 和 SnowLuma 适配器 1.3.3。把适配器源码目录命名为 `sl`，将其父目录和麦麦源码目录加入 `PYTHONPATH`。在独立测试环境把 `MAIBOT_INSTANCE_DIR` 指向空目录，执行 `python -m unittest discover -s tests -v`。测试模拟 FF Logs 和 QQ 网络请求。

</details>

## 素材与许可

插件代码采用 [MIT 许可](https://github.com/neal240/chacha-fflogs/blob/main/LICENSE)。排名数据来自 [FF Logs](https://www.fflogs.com/v2-api-docs/ff/character.doc.html)。副本缩略图和职业图标通过 [XIVAPI](https://v2.xivapi.com/docs/guides/assets/) 获取，游戏素材 © SQUARE ENIX，不在代码许可范围内。Noto Sans SC 字体按 [SIL OFL](https://github.com/neal240/chacha-fflogs/blob/main/fonts/OFL.txt) 分发。

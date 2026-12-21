# 小红书发送接入与交接

本文件记录截至 2026-11-12 已实现并实际验证的小红书发送方式，供后续维护者接手。配置示例使用相对目录；真实账号、群名称、Cookie、令牌和浏览器资料只保存在部署设备，不随仓库分发。

## 当前能力

| 能力 | 当前状态 |
| --- | --- |
| 指定小红书群的纯文字队列发送 | 已完成一次授权单群真实验收；仅限已校准的手动队列任务 |
| 专用 Chrome 登录状态复用 | 已实现，使用独立 `xhs-profile`，通过本机 CDP 连接 |
| 只读检查目标群、输入框和回显选择器 | 已实现，不切换会话、不填写、不发送；Chrome 浏览器级 CDP 不兼容时回退到页面级 CDP |
| 网页配置中点击登录、持续显示账号登录状态 | 已实现，群聊管理 → 连接状态；执行端每 60 秒只读检查，离线和过期报告不作为已登录 |
| 作品更新自动通知小红书群 | 已接入已登录且完成目标校准的文字群，仍需按目标群逐项真实验收 |
| 多群连续切换 | 尚未完成真实验收，当前发送按群列表中的唯一群名称定位 |
| 小红书图片群消息、笔记发布 | 尚未实现，图片任务会被驱动明确拒绝 |
| 提供小红书 token 后直接调用平台发送接口 | 尚未实现，当前驱动使用浏览器会话 |

`state().capabilities.xiaohongshu_group_sending` 表示小红书文字群目标已经接入更新通知队列；`xiaohongshu_group_text_calibrated` 反映当前执行端是否完成目标校准。只有目标渠道已启用、执行端状态为 `ready` 且群名称配置完整时，更新通知才会入队。

## 登录和配置保存在哪里

- Chrome 将专用窗口的登录状态保存在 `data/sender/xhs-profile/`。普通 Chrome 窗口的登录不会自动同步到该目录；登录过期后仍需要用户完成重新登录或验证。
- 本机 `data/sender/sender.json` 的 `xiaohongshu` 保存 `cdp_url`、专用目录 `profile_dir`、选择器和已确认的群绑定。首次点击网页登录会补齐缺失的浏览器配置；已有端口但缺少资料目录时拒绝检查连接，避免借用其他 Chrome。顶层 `token` 是 **Binding 执行端配对令牌**，不是小红书账号 token。
- Binding 网页数据库的 `groups` 保存渠道、群名称和启用状态；为兼容旧数据库仍保留内部 `identifier` 列。小红书由系统用群名称填充该列，用户不需要填写群标识；`delivery_jobs` 保存发送任务及结果。
- 执行端旁的 `sender-outcomes.sqlite3` 保存尚未被服务端确认的执行结果，防止网络中断后重发。不要删除这个文件来恢复任务。

这些本地文件和目录必须保留在忽略目录中。迁移电脑时，克隆 Git 仓库不会带来登录状态；恢复浏览器资料也不能保证跨设备的会话继续有效。

## 接入和诊断步骤

日常使用优先进入“群聊管理 → 连接状态”，在已配对的 Windows 执行端在线时点击“登录小红书”，在部署电脑弹出的专用 Chrome 窗口扫码。登录状态保存在原专用资料目录，登录有效时复用；页面提供“立即检测”，并显示真实检查时间、校准状态及命令处理结果。浏览器需在发送期间保持运行。

执行端每 60 秒检查一次，页面每 5 秒刷新状态。确认重新出现登录要求时，曾登录的账号显示红色“登录失效”；首次未登录、浏览器未连接、网络或页面异常、需要验证、执行端离线分别显示。超过 150 秒的报告不再放行小红书任务。失效时待发任务及次数保留，QQ 继续；恢复登录且配置已校准后继续领取原任务。`unknown` 保持人工核对，不自动重发。

网页登录和检测下发的是固定执行端命令，Docker 中的网页服务不会直接启动宿主机 Chrome。检测会优先通过页面级 CDP 读取现有小红书页面的固定认证属性；这能避开部分 Chrome 版本浏览器级 WebSocket 连接超时。下面的命令用于手动部署和维护诊断。

在已有引擎虚拟环境安装 `requirements-sender.txt`，并按 README 完成执行端配对。使用已安装的 Chrome 打开专用窗口：

```powershell
python -m film_share.xiaohongshu_browser --profile-dir .\data\sender\xhs-profile --port 18781
```

用户在这个窗口中登录小红书并打开获授权的目标群。发送时保持专用浏览器运行；CDP 仅监听本机，不映射到公网。不复制普通浏览器 Cookie，不读取或输出登录凭据。

本机校准使用 `cdp_url`、精确的 `page_url`，以及群列表、会话标题、输入框和本人消息选择器。一次真实验证使用过下列选择器，但网站结构变化后必须重新检查，不能把它们当成永久接口：

| 用途 | 配置键 | 曾验证的选择器 |
| --- | --- | --- |
| 纯群名列表 | `group_selector` | `.xhs-im-conv-item__name` |
| 当前会话标题 | `chat_header_selector` | `.xhs-im-chat-window__header-name` |
| 可编辑输入框 | `composer_selector` | `.xhs-im-input-bar-editor` |
| 本人消息回显 | `sent_message_selector` | `.chat-item__bubble--me` |

小红书群目标只保存群名称。发送驱动先在群列表中查找唯一的完全匹配名称，点击后再核对会话标题，名称不唯一或标题不一致就停止发送。旧版 `bound_targets` 和 `group_identity_selector` 配置会继续读取但不再作为必填条件。登录检测会优先使用配置页面，页面关闭或地址变化时只在同一专用浏览器的现有小红书页面中寻找可见认证标志，不会导航、切换群或使用普通 Chrome。页面级 CDP 检测和实际发送都会再次核对 Chrome 进程的资料目录；专用浏览器关闭、端口不可用或资料目录不匹配时返回浏览器不可用，不会让执行端退出，也不会把 QQ 任务一起阻塞。

正式发送时，若专用浏览器停在小红书发现页、没有群列表和聊天输入框，执行端会尝试点击唯一可见、指向同站 `/chat` 的“消息”入口。进入消息页后仍要核对群名唯一性、当前会话标题、草稿和本人消息回显。入口不唯一或地址异常时停止发送。登录探测和只读诊断均不会执行这一步。

只读诊断使用模块入口，避免与顶层 CLI 尚未转发的新参数混淆：

```powershell
python -m film_share.sender_agent --config .\data\sender\sender.json --diagnose-xiaohongshu --target-name "测试群名称" --diagnostic-file .\data\sender\xiaohongshu-diagnostic.json
```

诊断检查 CDP、唯一群名匹配、会话标题、可编辑输入框、空草稿和本人消息样本。`ready` 代表当前配置和目标通过这些检查，不代表未来一直有效，也不能代替独立账号登录状态检测。

## 项目如何发送

管理员会话下的 `POST /api/delivery/enqueue` 已能接收 `group_ids`、`message` 和 `operation_id`。它使用现有同源与 CSRF 保护，不是公开的 token 群发接口。调用方只选择已登记的目标，不传 Cookie 或选择器；仅保存群配置不触发发送。

网页的“群聊管理 → 连接状态”提供单群连通性测试。管理员必须明确选择一个已启用目标后，页面才会发送一条正文明确标注“Binding 群聊连通性测试”的测试消息。页面会用返回的队列任务标识轮询 `GET /api/delivery`，展示执行端确认的已发送、失败、结果待核对或超时状态，不会自动向全部群聊发送测试消息。

明确授权发送后，启动持续执行端：

```powershell
python -m film_share sender-agent --config .\data\sender\sender.json
```

该命令会领取队列中的真实待发任务，包括其他已配置渠道；仅验收指定任务时，应使用 `--once --job-id` 限定准确任务。常规开发测试不得运行真实队列。

发送经过队列去重、执行端单实例锁和服务端租约，再核对准确群目标及输入内容，最后核对新增本人消息回显和输入框清空。发送前失败进入 `failed`；已经触发发送但无法确认结果进入 `unknown`，不得作为普通失败自动重发。管理员可以在发送队列对 `failed` 任务执行“仅重试此条”，对 `unknown` 任务先查看目标群后明确确认已发送或未发送；服务端轮询不会自动重发。

## 维护与后续接入边界

登录入口和状态检测由配对的 Windows 执行端实现浏览器操作，再将脱敏状态回报网页。复用调试端口时核对运行进程的专用资料目录，无法核对则拒绝复用。Docker 容器不能直接代表宿主机桌面。账号登录状态、群目标发送就绪状态和执行端在线状态是三件事，需要分别判断。

“确认要求重新登录”可以标为登录失效；CDP 断开、浏览器关闭、网络失败或页面选择器变化不能直接认定账号失效。检查过程不读取私聊正文、不改写输入框、不发送测试消息。

后续接入作品自动通知时，沿用 `work_key`、精确目标绑定和现有队列；仍需确认自有网盘新增正片、验证自有分享、首次扫描仅建基线。图片和笔记发布需要独立验证与任务类型，不能沿用文字发送成功结论。

涉及 token 时先确认它是 Binding 配对令牌、浏览器会话凭据还是正式平台 OAuth 凭据。官方接口需要核实实际授权范围，不能将任意网页 token 包装为已实现的群发或笔记发布 API。凭据不进入队列、诊断、前端状态响应、日志或 Git。

相关实现：`film_share/sender_agent.py`、`film_share/xiaohongshu_browser.py`、`film_share/sender_transport.py`、`film_share/delivery_queue.py`、`film_share/web_services.py`、`film_share/channel_sessions.py`、`film_share/sender_channels.py`、`film_share/xiaohongshu_session.py`。设计与边界见 [登录状态设计](superpowers/specs/2026-11-12-xiaohongshu-login-design.md)。

本地模拟验证使用 `tests/test_sender_agent.py`、`tests/test_xiaohongshu_browser.py`；需要真实 DOM 测试时，设置 `BINDING_TEST_BROWSER=1` 后运行 `python -m unittest tests.test_xiaohongshu_dom -v`。DOM 测试使用虚构本地聊天页，不连接小红书或发送真实消息。

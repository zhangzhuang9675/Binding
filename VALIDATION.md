# 首阶段验证记录

初始验证：2026-11-04（Asia/Shanghai）。范围调整验证：2026-11-05。

## 环境

- Windows；Python 3.14.2。
- 现有转存服务目标：cloud-auto-save v0.8.18，Docker。
- 当前开发环境没有 Docker CLI；没有连接目标 Windows 设备。

## 已完成检查

| 检查 | 结果 |
| --- | --- |
| `python -m unittest discover -s tests -v` | 34 项通过 |
| `python -m compileall -q film_share tests` | 通过 |
| 以 Python 3.12 语法模式解析全部 8 个生产模块 | 通过；不等于 Python 3.12 运行实测 |
| `git diff --check` | 通过 |
| 虚构清单导入 → 待核实 → 确认对应 → 再次查询 | 通过 |
| 转存配置演练 | 输出 dry_run，不访问真实网盘 |
| 本地 HTTP 服务验证认证编码及 v0.8.18 配置响应结构 | 通过 |
| 代码审查后两项修正复核 | 配置响应解包、子目录匹配均通过 |

关键回归覆盖：同一目标更换来源仍不能绕过结果不明的转存记录；写接口超时和响应截断不自动重试；未登录响应不当成执行成功；目录和文件均符合任务匹配配置；删除重存模式关闭；一盘可用满足后续群消息门槛，但仅转存完成不满足。

源码参考：

- https://github.com/OzoO0/cloud-auto-save/blob/v0.8.18/app/run.py
- https://github.com/OzoO0/cloud-auto-save/blob/v0.8.18/quark_auto_save.py

## 尚未验证

- Docker 镜像构建与 Compose 容器运行。
- 用户真实双盘整盘扫描、账号认证与实际转存后目录结构。
- 自己的分享链接生成、在线可访问性验证。
- swangpan 实际搜索与链接提取。
- 海报文案生成、QQ 群和小红书群消息发送与登录保持。
- 真实日常定时运行、连载追更。

这份记录仅支持“首阶段本地核心通过验证”，不能作为完整自动运营或目标设备部署成功的证明。

## 2026-11-05 群消息范围调整

- 暂不生成或发布小红书笔记，交付目标改为 QQ 群和小红书群。
- 新增群目标和消息结构，校验支持的渠道、空目标、重复目标以及标题、正文、链接必填项；同一群标识在不同渠道可以分别使用。
- 消息支持多个分享链接和可选海报；单盘可用门槛改用 `can_deliver_group_message` 命名。
- `python -m unittest discover -s tests -v`：38 项通过。
- `python -m compileall -q film_share tests`：通过。
- `git diff --check`：通过。

本次未连接 QQ 或小红书，也未发送真实消息。实际发送端、按群保存回执与只重试失败群仍需后续接入和验收。

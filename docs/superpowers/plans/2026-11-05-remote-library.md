# 自动关联仓库 Implementation Plan

按 executing-plans 在当前会话执行，用户已确认自动关联方案；无需再次收集已确认的 Windows/Docker/v0.8.18 信息。

**Goal:** 保存并连接服务后自动发现可用账号、递归同步并显示仓库与已有任务。

**Architecture:** CasClient 只读目录规范化；RemoteLibrary 将账号/队列/目录/确认持久化到 web.sqlite3，服务指纹隔离；WebApp 组合本地清单和当前关联仓库；后台 worker 执行扫描，网页轮询状态。

**Spec:** `docs/remote-library-design.md`。

## Task 1：目录协议与扫描

Files: `film_share/cas_client.py`, `film_share/remote_library.py`, `film_share/web_store.py`, `tests/test_remote_library.py`。

- [x] 先写目录参数、返回验证、两盘递归、多账号/截断/错误类型/循环/恢复/服务隔离测试，验证缺失功能时失败。
- [x] 新增按 fid 的目录读取，支持可选 bridge，原百度 >=200 条明确标记不完整。
- [x] 实现服务指纹、账号唯一约束、持久扫描队列与进度；目录失败保留历史缓存，完整扫描才清理旧缓存。
- [x] 线程复用串行 worker，启动恢复在途目录，关闭采用停止信号；写入前检查扫描代次和服务指纹。

## Task 2：业务与 HTTP

Files: `web_services.py`, `web_server.py`, `tests/test_web_services.py`, `tests/test_web_server.py`。

- [x] 新增保存并连接、关联/解除、重新同步/停止、远程目录 API；账号与任务只保存白名单摘要。
- [x] state 返回当前服务关联账号/扫描进度/远程任务；仓库与匹配合并当前关联目录，确认按服务隔离。
- [x] 验证失败连接不保留成功状态，跨服务和取消后旧 worker 不能写入当前扫描，已有 CLI/手工清单兼容。

## Task 3：界面与兼容入口

Files: `web/src/remote.jsx`, `pages.jsx`, `main.jsx`, `styles.css`, `integrations/cas_binding_bridge.py`, `tests/test_cas_bridge.py`。

- [x] 基础配置改为保存并连接、自动发现账号、目录浏览/保存路径选择；仓库默认显示自动同步进度和同步操作。
- [x] 自动轮询运行中任务，不重置未保存表单；运行记录显示远程任务配置。
- [x] bridge 保留原服务初始化，通过认证与严格账号选择增加只读目录分页；测试真实分页返回和拒绝无效账号。
- [x] 前端构建、浏览器交互与代码独立审查，修复发现的问题。

## Task 4：验证和交付

- [x] 文档写清目标设备部署、bridge 可选安装和分页限制；不声称已连接用户另一台电脑。
- [x] 全量 Python、编译、前端构建、git diff 检查；重启本机 18679 服务，保留用户密码与配置。
- [ ] 提交并推送 Binding，检查 CI；网络不通时明确本地与远程状态。

## 验收记录

实现与模拟 HTTP 端到端验证已完成。真实服务仅在另一台电脑可访问，因此不声称已验证用户真实账号。独立审查提出的服务切换续扫、确认跨连接写入、刷新清空截断告警均已增加回归并修复。网页验证走完连接、双盘发现、自动仓库、目录选择保存、相近片名双盘候选与单盘确认。最终提交/推送、CI 结果以本次交付说明为准。

最终本地验证：76 项 Python 测试通过，compileall、前端构建和 diff 检查通过。Docker CLI 本机未安装，Docker 构建交给仓库 CI 验证。浏览器验收使用隔离测试数据与虚构账号，控制台无相关警告或错误。

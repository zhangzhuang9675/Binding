# Binding 网页后台 Implementation Plan

> 在当前会话按 superpowers:executing-plans 顺序执行，复用当前干净仓库，不新增代理或工作树。

**Goal:** 交付能本地登录、保存配置和管理现有核心能力的中文网页后台。

**Architecture:** React/Vite 静态前端与 Python 同源 HTTP API；网页设置使用独立 SQLite，仓库复用原数据库。Docker 多阶段构建，宿主只开放回环端口。

**Tech Stack:** Python 3.12+ 标准库、React、Vite、SQLite、unittest。

**Spec:** `docs/web-console-design.md`

## Global Constraints

- 只做电脑网页，不配置手机或公网访问。
- 小红书笔记暂停；QQ/小红书真实群发送未接通。
- 保存配置不触发网盘写入或群消息发送。
- 凭据本地保存，API 不读回明文令牌，不上传 data。
- 所有旧 CLI 命令和原仓库索引兼容。

## Task 1：持久设置与后台业务

Files: `film_share/web_store.py`, `film_share/web_services.py`, `tests/test_web_services.py`。

接口：`WebApp(data_dir).state()`, `.save_settings(payload)`, `.save_group(payload)`, `.delete_group(id)`, `.preview(payload)`, `.inventory(search,page)`, `.import_inventory(folders)`, `.match(payload,confirm=False)`。配置写入为全量校验后事务提交，令牌缺省/空值保留，显式清除单独字段。

- [x] 先编写测试并运行，确认缺少 WebApp 时失败。
- [x] 创建 SQLite 设置、群唯一索引与操作记录，提取 CLI 的清单/作品校验到共享 `catalog.py`。
- [x] 接入现有 Store 与 CasClient；只读连接测试返回账号摘要。
- [x] 测试持久化、凭据脱敏、无效配置不覆盖、群重复、模板/链接校验、仓库确认。

## Task 2：HTTP、登录与静态交付

Files: `film_share/web_server.py`, `film_share/cli.py`, `tests/test_web_server.py`。

接口：`create_server(host,port,data_dir)` 返回可停止的 ThreadingHTTPServer；`serve` CLI 启动它。API 路径统一 `/api/`，GET 会话与状态，POST 设置/群/预览/导入/匹配/只读测试。密码哈希不进入 state；请求不打印正文或令牌。

- [x] 先写本地真实 HTTP 测试：未登录拒绝、首次设置、登录退出、CSRF 拒绝、Host 拒绝、错误输入状态。
- [x] 使用 PBKDF2、随机会话、同源/CSRF 校验，限制请求大小和静态路径。
- [x] 运行新 HTTP 测试和原 CLI 测试。

## Task 3：六页中文界面

Files: `web/package.json`, `web/src/`, `web/index.html`, `web/vite.config.js`, `film_share/static/`。

- [x] 固定配色/字体/间距，实施侧栏与六个页面、登录/首次设置。
- [x] 所有请求检查响应状态，变更成功后重新读取状态；错误可见，按钮加载时防重复点击。
- [x] 配置保存、群增删改启停、模板保存预览、清单文件导入、分页搜索、确认对应、记录查询均连接真实 API。
- [x] 构建前端并在浏览器走通操作与空状态，修复布局/交互问题。

## Task 4：部署与交付

Files: `Dockerfile`, `compose.yaml`, `.github/workflows/check.yml`, `README.md`, `VALIDATION.md`。

- [x] 添加 Node 构建阶段；Compose web 绑定 `127.0.0.1:18679`，共享 data，不影响 core 演练。
- [x] 更新 Windows 和 Docker 启动说明、首次密码和功能边界。
- [x] 运行 `python -m unittest discover -s tests -v`、`python -m compileall -q film_share tests`、`npm run build`、`git diff --check`。
- [x] 浏览器验证、服务重启持久化验证、代码自查后提交并推送，检查 CI 结果。

## 执行记录

2026-11-05：Task 1–4 完成。49 项 Python 测试、前端构建、编译与差异格式检查通过；内置浏览器完成桌面交互和重启持久化验证。独立审查两项问题已修正并有回归覆盖。提交 57603a7 已推送 main；GitHub Actions 41982853075 的四项 Python 矩阵、前端构建、Docker 构建与网页启动检查全部通过。

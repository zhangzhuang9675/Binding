# 四种资源获取方式 Implementation Plan

> **For agentic workers:** Use superpowers:subagent-driven-development. 用户已逐项批准四种获取方式；独立 worktree 并行实现，由主会话集成。

**Goal:** 四种已确认获取方式都能进入统一候选库并回填登记。

**Architecture:** Telegram DOM 采集与服务 API 客户端分别实现，DiscoveryHub 负责持久化和缓存，WebApp 负责秘密配置及已认证接口。继续使用当前 React 页面。

**Tech Stack:** Python/SQLite/unittest、React/Vite、HTTP 标准库及已安装引擎依赖。

**Spec:** docs/superpowers/specs/2026-11-16-acquisition-adapters-design.md

## Global Constraints

- 起点 10c7a1c，主目录单一写入者，各并行实现使用独立 worktree。
- 不修改生产 data、不执行真实转存、创建分享或发送。
- 公开 API、错误和候选不得包含密码、token 或完整引擎配置。
- 来源结果仅供核对，不自动生成业务操作。

## Task 1: Telegram 适配器

Files: film_share/telegram_discovery.py、tests/test_telegram_discovery.py；第三方声明由协调者统一写入。

- [x] 先写虚构消息 DOM、多个消息、标题/链接/图片/时间、before 翻页、频道限制和网络失败测试，运行确认新增模块缺失。
- [x] 实现 search/probe/inspect，复用 CloudSaver 已公开的 DOM 与游标策略；配置无效或频道不可访问时用安全错误码。
- [x] 支持显式无凭据 HTTP 代理；禁止读取其他频道或任意 URL。
- [x] 相关测试通过，提交供协调者集成。

## Task 2: CloudSaver/PanSou/net 客户端

Files: film_share/service_discovery.py、tests/test_service_discovery.py。

- [x] 先测试 CloudSaver string/object 链接兼容、登录失效、PanSou 多盘结构、net 去重及格式失败，确认新增模块缺失。
- [x] 实现 search/probe，HTTP 请求只使用明确配置的服务，拒绝重定向，限制响应与超时，不回传上游正文或凭据。
- [x] 明确分页能力；不把未查询的新页伪装成加载结果。
- [x] 相关测试通过并提交。

## Task 3: 配置与前端

Files: web/src/resource-sources.jsx（抽取配置）、pages.jsx、discovery.jsx、discovery-model.js、相关 CSS 与模型测试。

- [x] 六类型配置；Telegram 频道地址/代理；CloudSaver 用户/密码；API token 可选；密码只显示已配置状态，支持保留/清除。
- [x] API 来源默认停用，空地址显示未配置；公开频道可多行配置。
- [x] 外部候选调用 resources/candidates/prefill {id}；继续支持网页及 Telegram 详情读取。
- [x] 模型测试与构建通过；静态文件由协调者统一生成。

## Task 4: 集成及验收

Files: web_services.py、discovery_hub.py、resource_discovery.py、web_server.py、tests/test_acquisition_integration.py、README.md、docs/MAINTAINING.md、THIRD_PARTY_NOTICES.md。

- [x] 测试秘密保留/清除/身份切换、指纹缓存失效和回填无远程写，再实现配置及路由。
- [x] 路由各来源到适配器；持久说明证据；根据固定安全错误码显示未配置、鉴权失败等状态。
- [x] 临时数据库与独立浏览器验收全部来源配置、混合搜索、候选回填和小屏布局。
- [x] 完整回归、Node 测试、npm ci/build、compileall、diff check；独立审查；提交推送。

## 集成验收记录（2026-11-16）

- 三个隔离 worktree 的适配器、前端实现已集成到当前开发分支；外部服务最后的响应边界与慢速响应体修复也已纳入。
- 集成回归覆盖秘密保留/清除与身份变更、已完成来源混合分页、描述证据保留、服务身份变化后不使用旧链接、空标题草稿、已认证与 CSRF 路由。
- 前端 34 项 Node 模型及路由测试通过；`npm ci`、`npm run build`、compileall 与 diff check 通过。构建有既有的大于 500 kB 主包提醒。
- 使用临时数据库、虚构 HTTP/DOM 和独立无登录浏览器：六类配置，1280/768/390/360 像素布局，秘密不回显、当前草稿检测、多源部分失败、持久候选、外部服务本地回填及 Telegram 消息详情通过。无页面脚本异常，无横向溢出，没有自动创建登记。
- 独立复审通过；服务响应体按剩余绝对时限读取，连接及响应头仍使用 Requests 的连接与空闲超时，不宣称全请求硬时限。
- 最终全量 Python 回归运行 838 项，9 项按平台或显式开关跳过，其余通过；服务与集成针对性 52 项通过。代码及生成静态文件提交推送当前开发分支，最终提交号以 Git 历史为准。
- 真实频道、外部服务账号和生产部署本轮未联测；没有转存、创建分享或发送。

# 资源发现与运行体验整体优化 Implementation Plan

> **For agentic workers:** Use superpowers:subagent-driven-development. 用户已授权连续完成本计划，协调者集成独立 worktree 的提交并统一验收。

**Goal:** 一次完成持久候选、多源搜索、来源诊断、作品复用、运行观测与移动端操作。

**Architecture:** 发现服务在 Binding SQLite 里保存规范化候选及配置指纹绑定的健康记录；搜索适配器继续使用现有安全读取器。运行观测读取实际引擎和当前 worker 状态。前端复用这些接口，保留人工核对与既有登记流程。

**Tech Stack:** Python、SQLite、unittest、React、Vite、现有内置转存引擎。

**Spec:** docs/superpowers/specs/2026-11-16-discovery-workflow-design.md

## Global Constraints

- 不修改真实部署 data、账号、群聊，不执行真实转存、创建分享或发送。
- 仅协调者在主工作目录写入；并行实现使用独立 worktree，共同起点为 3d9110e。
- 不回显 Cookie、令牌、完整引擎配置和私人日志；文档使用相对路径。
- 来源链接不能代替自有分享；相近名称不能自动证明相同作品。

### Task 1: 持久候选和多来源后端

Files: film_share/discovery_hub.py、film_share/resource_discovery.py、film_share/web_store.py、film_share/web_services.py、film_share/web_server.py；tests/test_discovery_hub.py 和相关现有测试。

- [x] 先写并运行候选持久化、并发去重、来源预检、多源部分失败、缓存与接口认证测试，确认新增能力缺失。
- [x] 实现设计约定的 search/candidates/status/health/check 接口，保持旧响应字段兼容。
- [x] 复用已有正式片名与登记做可信只读关联；支持忽略与恢复。
- [x] 运行相关测试并提交；协调者检查迁移兼容和完整回归。

### Task 2: 实际运行诊断与配置引导数据

Files: film_share/operations.py、film_share/worker_health.py、film_share/followup.py、film_share/update_notifications.py、integrations/cas_admin_bridge.py、film_share/cas_client.py；tests/test_operations.py 和相关 bridge 测试。

- [x] 写并运行心跳过期、调度未知、实际 next_run、组件隔离、无敏感数据和无远程业务写入测试。
- [x] 增加只读引擎调度诊断和 worker 阶段/时刻记录；网络失败返回未知。
- [x] 提供 operations 摘要及步骤/能力数据；协调者注册路由和 Docker 健康入口。
- [x] 运行相关测试并提交。

### Task 3: 前端搜索、候选库和来源管理

Files: web/src/discovery.jsx、web/src/discovery-model.js、web/src/pages.jsx、web/src/discovery.css；相关模型测试。

- [x] 基于设计接口实现多选来源、逐源结果、候选留存/筛选/忽略恢复/读取回填。
- [x] 来源设置沿用现有组件，检查当前编辑配置并显示健康状态和错误。
- [x] 用稳定候选键合并分页；保护过期请求，不混合不同关键词/来源结果。
- [x] 模型测试覆盖筛选和分页身份；构建后提交源码，产物由协调者统一生成。

### Task 4: 集成、配置引导、周计划和手机验收

Files: web/src/operations.jsx、web/src/overview.jsx、web/src/transfer-tasks.jsx、web/src/catalog-inventory.jsx、web/src/styles.css、film_share/web_server.py、film_share/health.py、Dockerfile、README.md、docs/MAINTAINING.md。

- [x] 集成只读 operations、health/live、health/ready 路由，验证未登录诊断被拒绝及健康响应最小化。
- [x] 增加运行状态/周计划与引导入口，逐网盘解释全流程支持。
- [x] 增加点击查看完整目录入口，在虚构数据环境检查 360/390/768px 的来源/候选/目录/弹窗交互。
- [x] 运行 Node 模型测试、npm ci/build、Python 全量、compileall、diff check，审查静态产物与文档。

交付方式：将本批实现和生成的静态文件一起提交并推送当前分支；部署目录的构建和服务重启单独记录，不能以分支提交代替部署验收。

## 验证记录

- Python 全量回归：788 项，结果 OK，其中 9 项按环境条件跳过；测试使用安装引擎依赖的项目虚拟环境。
- Node 模型与路由测试：28 项通过，覆盖来源证据切换、www 别名兼容、候选身份与关联投影。
- 浏览器验收使用临时数据库、虚构来源响应和独立无头 Chrome，检查 1280、768、390、360px；无页面横向溢出及应用控制台错误。没有连接真实网盘或发送消息。
- 候选关联使用请求内索引与批量证据读取；虚构 2,000 候选、300 登记、读取首页 20 条的同机基准从约 10.4 秒降至约 0.14 秒。此值不代表远程网站响应速度。
- 本机未安装 Docker，未运行镜像构建或容器验收；本机就绪接口已用临时服务验证。

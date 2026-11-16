# 自动选片 Implementation Plan

> 使用隔离worktree并行开发，主会话集成。用户已确认自动保存候选、核对后登记，不重复请求相同范围的批准。

**Goal:** 恢复自动选片入口，真实榜单驱动每日选择与资源搜索，保存可核对候选。
**Architecture:** 热门适配器 + SQLite持久选择器 + 现有DiscoveryHub/仓库 + React页面。
**Spec:** docs/superpowers/specs/2026-11-16-auto-selection-design.md

- [ ] 热门提供方：先测失败再实现公开豆瓣近期/兼容榜单，无Cookie与模拟回退。
- [ ] 选择器：先测迁移、查重、每日额度、双盘/单盘、并发/恢复/配置变化，再实现后台和持久状态。
- [ ] 前端：自动选片页、配置、记录与候选回填；Node模型测试及小屏适配。
- [ ] 集成：只读完整仓库、已启用来源、登录/CSRF路由、worker生命周期、回填来源核对。
- [ ] 虚构数据浏览器联调；npm ci/build、完整Python回归、compileall/diffcheck；独立审查、提交推送。

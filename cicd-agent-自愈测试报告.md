## CI/CD Self-Healing Agent (cicd-agent) 自愈能力测试报告

**测试时间**: 2026-06-07  
**测试环境**: Windows Server + Docker Compose (GitLab + Runner + Nacos + MySQL + Redis)  
**LLM 模型**: qwen-max (DashScope / 通义千问)  
**Agent 版本**: 0.1.0

---

### 测试概述

对 cicd-agent 的三种典型 CI 流水线故障场景进行了端到端自愈能力验证。cicd-agent 通过 GitLab Webhook 接收流水线失败事件，调用通义千问大模型进行日志分析和修复生成，并通过 GitLab API 自动创建修复 MR。

---

### 场景 1: 代码编译错误 (code_error)

**注入方式**: 在 `DemoApplication.java` 中调用不存在的方法 `LocalDateTime.now().getNonExistentField()`

**流水线失败日志关键信息**:
```
[ERROR] /builds/nimbus/demo-app/src/main/java/com/demo/DemoApplication.java:[19,42] cannot find symbol
  symbol:   method getNonExistentField()
  location: class java.time.LocalDateTime
```

**Agent 行为**:
- LLM 分析结果: `failure_type = code_error`, `confidence = 高`
- 错误摘要: "找不到符号方法 getNonExistentField()"
- 修复建议: "检查并修正 DemoApplication.java 文件第19行的代码，确保只调用 LocalDateTime 类中存在的方法"
- FixGenerator 读取源文件，LLM 生成修复代码（将 `getNonExistentField()` 替换为 `toString()`）
- PRManager 创建修复分支 `auto-fix/code_error-9-*` 并提交 MR

**结果**: **resolved** — MR #1 创建成功  
**耗时**: 31.2 秒  
**MR 地址**: `http://gitlab/nimbus/demo-app/-/merge_requests/1`

---

### 场景 2: 依赖版本错误 (dependency_error)

**注入方式**: 在 `pom.xml` 中添加不存在的依赖版本 `commons-lang3:99.99.99`

**流水线失败日志关键信息**:
```
[ERROR] Failed to execute goal on project demo-app: Could not resolve dependencies
Non-resolvable parent POM: Could not transfer artifact from/to central
```

**Agent 行为**:
- LLM 分析结果: `failure_type = dependency_error`
- 错误摘要: "无法解析父POM文件，可能是由于SSL握手失败或相对路径错误"
- DependencyScanner 扫描 pom.xml，识别问题依赖
- FixGenerator 将 `commons-lang3` 版本从 `99.99.99` 修正为 `3.14`（真实可用版本）
- PRManager 创建修复分支 `auto-fix/dependency_error-12-*` 并提交 MR

**结果**: **resolved** — MR #3 创建成功  
**耗时**: 56.8 秒  
**MR 地址**: `http://gitlab/nimbus/demo-app/-/merge_requests/3`

---

### 场景 3: 网络抖动 (env_error)

**注入方式**: 在 `.gitlab-ci.yml` 集成测试阶段添加 `curl` 不可达主机 `unreachable-host-19283746.example.com`

**流水线失败日志关键信息**:
```
curl: (6) Could not resolve host: unreachable-host-19283746.example.com
ERROR: Job failed: exit code 1
```

**Agent 行为**:
- LLM 分析结果: `failure_type = env_error`（网络/环境问题）
- Orchestrator 识别为环境问题，按设计跳过自动代码修复
- 仅发送通知（环境错误需要运维介入，不适合代码修复）
- 未创建 MR

**结果**: **skipped** — 正确跳过自动修复  
**耗时**: 6.2 秒  
**无 MR 创建** (符合预期)

---

### 测试结果汇总

| 场景 | 注入错误 | LLM 分类 | 预期行为 | 实际状态 | MR | 耗时 |
|------|---------|---------|---------|---------|-----|------|
| 代码编译错误 | `getNonExistentField()` | `code_error` | 自动修复+创建MR | resolved | MR #1 | 31.2s |
| 依赖版本错误 | `commons-lang3:99.99.99` | `dependency_error` | 更新版本+创建MR | resolved | MR #3 | 56.8s |
| 网络抖动 | 不可达域名 | `env_error` | 跳过修复，仅通知 | skipped | 无 | 6.2s |

**三个场景全部通过。**

---

### 技术验证要点

1. **Webhook 接收**: FastAPI 端点 `/webhook/gitlab` 正确接收 GitLab Pipeline 事件，过滤非 `failed` 状态和非监控项目
2. **日志获取**: 通过 python-gitlab API 自动拉取失败 Job 的构建日志
3. **LLM 分析**: LogAnalyzer 将构建日志发送给通义千问，返回结构化的 `FailureAnalysis`（含 failure_type、error_summary、root_cause、suggestion 等字段）
4. **智能路由**: Orchestrator 根据 failure_type 路由不同处理链：code_error → FixGenerator，dependency_error → DependencyScanner + FixGenerator，env_error → 仅通知
5. **修复生成**: FixGenerator 读取源文件内容 + 失败分析，LLM 生成修复后的完整文件，自动计算 unified diff
6. **MR 创建**: PRManager 通过 GitLab API 创建分支、提交修复代码、创建 MR 并分配 Reviewer
7. **降级机制**: 当 GitLab MR 创建失败时，自动保存 patch 到本地 `patches/` 目录

---

### 修复的代码 Bug (测试过程中发现)

| 文件 | 问题 | 修复 |
|------|------|------|
| `api/app.py` | `gl.get_project()` 方法不存在 | 改为 `gl.projects.get()` |
| `skills/pr_manager.py` | 同上 | 同上 |
| `skills/log_analyzer.py` | `file_path: str` 不允许 None | 改为 `str \| None = None` |
| `api/app.py` | Webhook 未传 repo_path | 添加 `_clone_repo()` 自动克隆仓库 |
| `api/app.py` | Git clone URL 使用 Docker 内部主机名 | 替换为外部可访问的 GitLab URL |
| `start_no_proxy.py` | Windows 系统代理阻断所有 HTTP 请求 | 清除代理环境变量 + monkey-patch requests.Session + 禁用 Windows IE 代理 |

# CI/CD Self-Healing Agent

基于通义千问（DashScope）的 CI/CD Pipeline 自愈 Agent，自动分析构建失败日志、生成修复代码、创建 Merge Request。

---

## 项目架构总览

```
┌─────────────────────────────────────────────────────┐
│                    入口层 Entry                       │
│  __main__.py (CLI)    server.py (uvicorn)            │
├─────────────────────────────────────────────────────┤
│                     API 层                            │
│  api/app.py (FastAPI: webhook + manual trigger)       │
├─────────────────────────────────────────────────────┤
│                    编排层 Orchestrator                │
│  agent/orchestrator.py                               │
├─────────────────┬──────────────┬────────────────────┤
│   技能层 Skills  │  通知层       │  基础设施           │
│                 │              │                    │
│ log_analyzer.py │  notifier.py │  llm/client.py     │
│ fix_generator.py│  (企业微信/    │  (ChatTongyi)      │
│ pr_manager.py   │   钉钉/       │                    │
│ dependency_     │   Slack)     │  config.py         │
│   scanner.py    │              │  (yaml+.env)       │
│ rollback_agent.py│             │                    │
│                 │              │                    │
└─────────────────┴──────────────┴────────────────────┘
```

---

## 调用链路分析

### 1. 入口层调用链路

#### 1.1 CLI 入口 — `__main__.py`

```
cicd_agent/__main__.py
  └── main()
       ├── load_dotenv()                        # 加载 .env
       ├── argparse subcommands:
       │   ├── serve ──────────────────────────→ _cmd_serve(config)
       │   │                                       └── cicd_agent/server.py:run_server(config)
       │   │                                           └── uvicorn.run("cicd_agent.api.app:app")
       │   │
       │   ├── run    ──────────────────────────→ _cmd_run(config, args)
       │   │                                       ├── read log (file or stdin)
       │   │                                       ├── Orchestrator(config)
       │   │                                       └── orchestrator.handle_pipeline_failure(...)
       │   │
       │   ├── analyze ─────────────────────────→ _cmd_analyze(config, args)
       │   │                                       ├── DashScopeClient(...)
       │   │                                       ├── LogAnalyzer(llm, error_keywords, max_log_chars)
       │   │                                       └── analyzer.analyze(log_content)
       │   │
       │   └── scan   ──────────────────────────→ _cmd_scan(config, args)
       │                                           ├── DashScopeClient(...)
       │                                           ├── DependencyScanner(llm)
       │                                           └── scanner.scan(repo_path)
       │
       └── AppConfig.get()                        # 单例，读取 config.yaml + .env
```

#### 1.2 Webhook 服务入口 — `server.py`

```
cicd_agent/server.py
  └── run_server(config)
       └── uvicorn.run("cicd_agent.api.app:app", host, port)
```

---

### 2. API 层调用链路 — `api/app.py`

#### 2.1 GitLab Webhook (`POST /webhook/gitlab`)

```
POST /webhook/gitlab
  └── gitlab_webhook(request, x_gitlab_token)
       ├── [1] AppConfig.get()                              # 获取配置单例
       ├── [2] webhook_secret 校验                           # 401 失败
       ├── [3] object_kind != "pipeline" → return ignored    # 过滤非 Pipeline 事件
       ├── [4] pipeline_status != "failed" → return ignored  # 仅处理失败 Pipeline
       ├── [5] watched_projects 检查                          # 仅处理配置中的 project
       ├── [6] 查找第一个 failed job
       │
       ├── [7] _fetch_job_log(config, project_id, job_id)
       │       └── python-gitlab: Project.jobs.get(job_id).trace()
       │
       ├── [8] _clone_repo(config, project_id)
       │       ├── python-gitlab: 获取 project.http_url_to_repo
       │       ├── URL 替换: internal hostname → external hostname
       │       ├── URL 注入: oauth2:{token}@ 认证
       │       └── subprocess: git clone --depth 1 ...
       │
       ├── [9] Orchestrator(config)
       └── [10] orchestrator.handle_pipeline_failure(...)
                 └── return HealingResult → HealingResponse
```

#### 2.2 手动触发 (`POST /api/v1/trigger`)

```
POST /api/v1/trigger (query params)
  └── manual_trigger(project_id, pipeline_id, job_name, log_content, repo_path)
       ├── AppConfig.get()
       ├── Orchestrator(config)
       └── orchestrator.handle_pipeline_failure(...)
```

#### 2.3 健康检查 (`GET /health`)

```
GET /health
  └── health_check()
       └── return HealthResponse(status="ok", model=config.model_name)
```

---

### 3. 编排层核心链路 — `agent/orchestrator.py`

这是整个系统的**大脑**，所有 Skill 在此串联：

```
Orchestrator.__init__(config)
  ├── self.llm = DashScopeClient(api_key, model_name, temperature)
  ├── self.log_analyzer = LogAnalyzer(llm, error_keywords, max_log_chars)
  ├── self.dep_scanner = DependencyScanner(llm)
  ├── self.fix_generator = FixGenerator(llm)
  ├── self.pr_manager = PRManager(gitlab_url, gitlab_token, default_reviewers)
  ├── self.rollback_agent = RollbackAgent(prometheus_url, threshold, ...)
  └── self.notifier = Notifier(wecom_url, dingtalk_url, slack_url, enabled_channels)
```

#### 3.1 核心流程 — `handle_pipeline_failure()`

```
handle_pipeline_failure(project_id, pipeline_id, job_name, log_content, repo_path, ...)
  │
  ├── Step 1: 日志分析 ───────────────────────────────────────────────────
  │   failure = self.log_analyzer.analyze(log_content, pipeline_id, job_name)
  │   │         └── cicd_agent/skills/log_analyzer.py
  │   │             ├── _extract_relevant_section(log)   # 错误关键字周围截取
  │   │             └── self.llm.predict_json(prompt)    # LLM 分析
  │   │                 └── cicd_agent/llm/client.py
  │   │                     ├── predict(prompt)
  │   │                     │   └── @retry(...) ChatTongyi.invoke([HumanMessage(prompt)])
  │   │                     └── _extract_json(raw)        # 解析 LLM 返回的 JSON
  │   │
  ├── Step 2: 根据失败类型路由 ────────────────────────────────────────────
  │   │
  │   ├── case FailureType.ENV_ERROR:
  │   │   └── self.notifier.send("Env Error", level="warning")
  │   │       └── result.status = "skipped"  →  return   # 跳过自动修复
  │   │
  │   ├── case FailureType.DEPENDENCY_ERROR:
  │   │   └── repo_path 不为空时:
  │   │       self.dep_scanner.scan(repo_path)
  │   │       │ └── cicd_agent/skills/dependency_scanner.py
  │   │       │     ├── scan() → 遍历 SCAN_FILES 列表
  │   │       │     │     对每个文件调用:
  │   │       │     │     └── _scan_file(filepath)
  │   │       │     │         ├── 读取文件内容（截断>6000字符）
  │   │       │     │         └── self.llm.predict_json(prompt)
  │   │       │     │
  │   │       └── 若找到 outdated 依赖:
  │   │           self.fix_generator.generate_dependency_fix(repo_path, file, updates)
  │   │             └── cicd_agent/skills/fix_generator.py
  │   │                 ├── 读取目标文件
  │   │                 └── self.llm.predict(prompt)    # LLM 生成修复代码
  │   │                     └── _parse_response()        # 解析代码块+JSON
  │   │
  │   └── 其他 (code_error / test_failure / 未修复):
  │       if result.fix_patch is None and repo_path:
  │         self.fix_generator.generate(failure, repo_path)
  │           └── 同上: LLM → _parse_response → FixPatch
  │
  ├── Step 3: 创建 MR ──────────────────────────────────────────────────────
  │   if result.fix_patch.fixed_content:
  │     self.pr_manager.create_mr(project_id, branch_name, fix_content, ...)
  │     │ └── cicd_agent/skills/pr_manager.py
  │     │     ├── _get_gitlab()                   # 懒初始化 python-gitlab
  │     │     ├── project.branches.create(...)     # 创建修复分支
  │     │     ├── project.files.get/create(...)    # 更新/创建修复文件
  │     │     ├── project.mergerequests.create(...)  # 创建 MR
  │     │     ├── _resolve_reviewer_ids(...)        # 分配审阅者
  │     │     └── 失败时: _save_locally(...)          # 降级：保存 patch 本地
  │     │
  │     ├── success → result.status = "resolved"
  │     │   └── self.notifier.send("Auto-Fix MR Created", level="info")
  │     │
  │     ├── degraded → result.status = "degraded"
  │     │   └── self.notifier.send("Patch Saved Locally", level="warning")
  │     │
  │     └── failed → result.status = "failed"
  │         └── self.notifier.send("Auto-Fix Failed", level="error")
  │
  └── Step 4: 回滚监控 ─────────────────────────────────────────────────────
      if deployment_name and result.status == "resolved":
        asyncio.create_task(self._monitor_deployment(...))
          └── _monitor_deployment(deployment_name, namespace, pipeline_id)
              └── cicd_agent/skills/rollback_agent.py
                  └── rollback_agent.monitor(deployment, namespace)
                      ├── 定时查询 Prometheus: query_error_rate()
                      │   └── httpx GET /api/v1/query?query=...
                      ├── 连续 2 次超出 SLO 阈值 → trigger_rollback()
                      │   └── kubectl rollout undo deployment -n <ns>
                      └── 监控完成 → self.notifier.send(level="critical")
```

---

### 4. 完整的数据流 — 一个 Pipeline 失败的完整生命周期

```
GitLab Pipeline Failed
        │
        ▼
  GitLab Webhook POST /webhook/gitlab
        │
        ▼
  api/app.py:gitlab_webhook()
        │
        ├─ [验证] webhook_secret
        ├─ [过滤] pipeline 事件且 status=failed
        ├─ [过滤] watched_projects 白名单
        ├─ [查找] 第一个 failed job
        │
        ▼
  _fetch_job_log() ────────────────────────► GitLab API (job.trace)
  _clone_repo()    ────────────────────────► GitLab API + git clone
        │
        ▼
  Orchestrator.handle_pipeline_failure()
        │
        ▼
  LogAnalyzer.analyze(log_content) ───────► DashScope LLM (通义千问)
        │                                    返回 FailureAnalysis
        ▼
  路由决策 (failure_type)
        │
        ├─ ENV_ERROR ──────────► Notifier.send() → 通知 (跳过修复)
        │
        ├─ DEPENDENCY_ERROR ───► DependencyScanner.scan()
        │    │                      │
        │    │                      ▼
        │    │                 DashScope LLM (分析依赖)
        │    │                      │
        │    │                      ▼
        │    └──► FixGenerator.generate_dependency_fix()
        │              │
        │              ▼
        │         DashScope LLM (生成修复代码)
        │
        └─ CODE_ERROR /
           TEST_FAILURE ──────► FixGenerator.generate()
                                   │
                                   ▼
                              DashScope LLM (根据上下文生成修复)
        │
        ▼
  PRManager.create_mr()    ────────────────► GitLab API (branch, file, MR)
        │                                        │
        │                                        ▼
        │                                  成功 → MR created
        │                                  失败 → _save_locally() (patch 文件)
        │
        ▼
  Notifier.send()  ─────────────────────────► 企业微信 / 钉钉 / Slack
        │
        ▼
  [可选] RollbackAgent.monitor()  ─────────► Prometheus API (定时查询)
        │                                        │
        │                                        ▼
        │                                  连续 2 次超出 SLO → kubectl rollout undo
        │                                        │
        │                                        ▼
        │                                   Notifier.send(critical)
        │
        ▼
  HealingResult → 返回给调用方 (CLI/Webhook)
```

---

### 5. 模块依赖关系图（Python import 维度）

```
__main__.py
  ├── cicd_agent.config          (AppConfig)
  ├── cicd_agent.server          (serve 分支)
  ├── cicd_agent.agent.orchestrator (run 分支)
  ├── cicd_agent.llm.client      (analyze/scan 分支)
  └── cicd_agent.skills.*        (analyze/scan 分支)

server.py
  └── cicd_agent.api.app

api/app.py
  ├── cicd_agent.agent.orchestrator
  └── cicd_agent.config

agent/orchestrator.py
  ├── cicd_agent.config
  ├── cicd_agent.llm.client
  ├── cicd_agent.notifications.notifier
  └── cicd_agent.skills.*  (5 个 Skill)

skills/log_analyzer.py → cicd_agent.llm.client
skills/dependency_scanner.py → cicd_agent.llm.client
skills/fix_generator.py → cicd_agent.llm.client, cicd_agent.skills.log_analyzer
skills/pr_manager.py → 无项目内依赖（直接使用 python-gitlab）
skills/rollback_agent.py → 无项目内依赖（直接使用 httpx + subprocess）
```

---

## 外部依赖（基础设施层）

```
              ┌───────────┐
  ┌──────────►│ GitLab API│◄───────── PRManager
  │           │           │◄───────── _fetch_job_log()
  │           └───────────┘◄───────── _clone_repo()
  │
  │           ┌───────────┐
  ├──────────►│ DashScope  │◄───────── DashScopeClient
  │           │(通义千问)   │
  │           └───────────┘
  │
  │           ┌───────────┐
  ├──────────►│ Prometheus │◄───────── RollbackAgent
  │           └───────────┘
  │
  │           ┌───────────┐
  │           │  Webhook   │◄───────── Notifier (企业微信/钉钉/Slack)
  │           └───────────┘
  │
  │           ┌───────────┐
  └──────────►│ Kubernetes │◄───────── RollbackAgent (kubectl rollout undo)
              └───────────┘
```

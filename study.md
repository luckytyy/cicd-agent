# 项目深入分析手册

本文档深入分析 cicd-agent 的代码修改机制、技术栈组成、以及项目组件数量统计。

---

## 一、代码修改机制详解

### 核心问题：这个项目是怎么读取代码、修改代码、写回代码的？

整个流程分为三个阶段：**读取 → 生成修复 → 应用修改**，使用**标准库 + LLM + GitLab API**，没有任何特殊工具。

---

### 阶段 1：读取项目代码

**方式：操作系统文件读取（Python 标准库）**

```
api/app.py:_clone_repo()
         │
         └── subprocess.run(["git", "clone", "--depth", "1", clone_url, repo_dir])
             │
             ▼
             本地临时目录 (tempfile.mkdtemp)
             │
             ▼
skills/fix_generator.py:generate()
         │
         └── Path(repo_path / target_file).read_text(encoding="utf-8")
```

| 步骤 | 代码位置 | 方式 |
|---|---|---|
| 克隆仓库 | `api/app.py:225-258` | `subprocess.run(["git", "clone", ...])` — 执行系统 `git` 命令 |
| 读取文件 | `skills/fix_generator.py:103` | `Path.read_text(encoding="utf-8", errors="replace")` — Python 标准库文件读取 |

**关键点：**
- 没有使用任何特殊的代码解析库（没有 AST 解析器、没有 Tree-sitter、没有 LSP）
- 仓库通过 GitLab API 获取克隆 URL，然后调用系统 `git clone` 命令
- 文件通过 Python 内建的 `Path.read_text()` 直接读取为纯文本字符串
- 大文件（>4000字符）被直接截断，只保留前 4000 字符

---

### 阶段 2：生成修复代码

**方式：LLM 文本生成（DashScope / 通义千问）+ 正则解析**

```
FixGenerator.generate(failure, repo_path)
  │
  ├── [读取文件]  Path.read_text() → original_content
  │
  ├── [构造 Prompt]  失败分析 + 文件内容 → 发送给 LLM
  │     prompt = f"""
  │     {SYSTEM_PROMPT}
  │     错误类型: {failure.failure_type}
  │     错误位置: {failure.location}
  │     ...
  │     === 文件当前内容 ===
  │     {content_for_llm}
  │     """
  │
  ├── [调用 LLM]  self.llm.predict(prompt)
  │     └── cicd_agent/llm/client.py
  │         └── @retry(3次, 指数退避)
  │             └── ChatTongyi.invoke([HumanMessage(content=prompt)])
  │                 └── 返回: 纯文本字符串（含代码块和 JSON）
  │
  └── [解析结果]  _parse_response(target_file, original_content, raw)
                   │
                   ├── 正则提取代码块: re.search(r"```(?:\w*)\s*\n(.*?)```", raw, re.DOTALL)
                   ├── 提取 JSON 元数据: raw.split("---分隔---")[1]
                   ├── 生成 Unified Diff: difflib.unified_diff(original, fixed)
                   └── 返回 FixPatch(file_path, original, fixed, diff, explanation, confidence, fix_type)
```

**核心库：**

| 库 | 用途 | 是特殊工具吗？ |
|---|---|---|
| `langchain_community.chat_models.ChatTongyi` | 通义千问的 LangChain 封装 | 标准 LLM SDK（不是 MCP，不是 function calling） |
| `dashscope` | 阿里云通义千问 SDK | 标准 SDK |
| `re` (标准库) | 正则提取代码块和 JSON | Python 标准库 |
| `difflib` (标准库) | 生成 Unified Diff | Python 标准库 |
| `tenacity` | LLM 调用重试 | 标准第三方库（指数退避重试） |

**关键点：**
- **没有使用任何工具调用（Tool Call / Function Calling）**。LLM 的响应是纯文本，不是结构化输出
- JSON 结构化输出是通过 **Prompt 工程** 实现的：在 System Prompt 中要求 LLM 返回 JSON 格式，然后通过正则解析
- 没有使用 MCP（Model Context Protocol）
- 没有使用 OpenAI function calling 或 similar
- 修复代码的质量依赖 LLM 能力，没有语法校验或类型检查

---

### 阶段 3：应用修改到代码仓库

**方式：GitLab API（python-gitlab 库）**

```
PRManager.create_mr(project_id, branch_name, fix_content, file_path, ...)
  │
  ├── self._get_gitlab()
  │     └── gitlab.Gitlab(url, private_token=token)  # python-gitlab 客户端
  │
  ├── project.branches.create({"branch": branch_name, "ref": default_branch})
  │     └── GitLab API: POST /projects/:id/repository/branches
  │
  ├── project.files.get(file_path=file_path, ref=branch_name)
  │   ├── 存在 → f.save(branch=branch_name, commit_message=...)   # 更新文件
  │   └── 不存在 → project.files.create({...})                     # 新建文件
  │     └── GitLab API: PUT/GET /projects/:id/repository/files
  │
  ├── project.mergerequests.create({
  │       "source_branch": branch_name,
  │       "target_branch": default_branch,
  │       "title": mr_title,
  │       "description": mr_body,
  │   })
  │     └── GitLab API: POST /projects/:id/mergerequests
  │
  └── 失败时: _save_locally(...)
        └── Path("patches/").write_text(fix_content)
            └── 降级：保存到本地 .patch 文件
```

**核心库：**

| 库 | 用途 | 说明 |
|---|---|---|
| `python-gitlab` | GitLab API Python SDK | 标准 SDK，封装 GitLab REST API |
| `Path.write_text()` (标准库) | 降级时保存 patch 文件 | Python 标准库 |

**关键点：**
- 代码修改不是直接写本地文件，而是通过 **GitLab API** 在远程仓库创建分支 → 提交文件 → 创建 MR
- `python-gitlab` 是官方 GitLab API 的 Python 绑定，不是特殊工具
- 有 **优雅降级** 机制：GitLab API 失败时，patch 会被保存到本地 `patches/` 目录

---

### 完整修改链路总结

```
                                          ┌──────────────────┐
                                          │   GitLab Pipeline │
                                          │    (构建失败)     │
                                          └────────┬─────────┘
                                                   │
                                                   ▼
                                          ┌──────────────────┐
                                          │  _fetch_job_log()───► python-gitlab SDK
                                          │  _clone_repo()   ───► subprocess("git clone")
                                          │                      + python-gitlab SDK
                                          └────────┬─────────┘
                                                   │
                                                   ▼
┌──────────────────────────────────────────────────────────────────────────┐
│                     FixGenerator.generate()                             │
│                                                                         │
│  ┌───────────┐    ┌──────────────┐    ┌────────────────┐               │
│  │ Path      │───►│ ChatTongyi   │───►│ re + difflib   │               │
│  │ .read_    │    │ (通义千问)    │    │ 正则提取代码块  │               │
│  │ text()    │    │ 生成修复代码  │    │ 生成 Unified   │               │
│  │ 读文件    │    │              │    │ Diff           │               │
│  └───────────┘    └──────────────┘    └────────────────┘               │
│                                                                         │
│  使用: 标准库文件IO   使用: LangChain+     使用: 标准库 re + difflib    │
│                       DashScope SDK                                    │
└──────────────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌──────────────────────────────────────────────────────────────────────────┐
│                     PRManager.create_mr()                               │
│                                                                         │
│  ┌───────────────────┐    ┌────────────────────┐                       │
│  │ python-gitlab SDK │───►│ GitLab API         │─── MR Created!        │
│  │ 创建分支 → 提交    │    │ (CRUD repository   │                       │
│  │ 文件 → 创建 MR    │    │  files + MR)       │                       │
│  └───────────────────┘    └────────────────────┘                       │
│                              │ (失败时)                                 │
│                              ▼                                          │
│                       ┌──────────────┐                                 │
│                       │ Path.write_  │ 本地 patch 文件                  │
│                       │ text() 降级  │ (patches/*.patch)               │
│                       └──────────────┘                                 │
└──────────────────────────────────────────────────────────────────────────┘
```

---

### 结论：用了什么"特殊"技术和没用什么？

**用了（全为标准/通用技术）：**
| 技术 | 类型 | 作用 |
|---|---|---|
| `langchain_community.chat_models.ChatTongyi` | LLM SDK | 调用通义千问 LLM |
| `dashscope` | 阿里云 SDK | 通义千问底层 SDK |
| `python-gitlab` | GitLab SDK | GitLab API 交互 |
| `httpx` | HTTP 客户端 | Prometheus 查询、通知发送 |
| `tenacity` | 重试库 | LLM 调用自动重试 |
| Python 标准库 `Path`, `re`, `difflib`, `subprocess` | 标准库 | 文件读写、正则、diff、git clone |

**没用的技术（行业内常见但本项目没有用）：**
| 技术 | 说明 |
|---|---|
| ⛔ **MCP (Model Context Protocol)** | 没有使用任何 MCP 服务器或客户端 |
| ⛔ **LLM Tool/Function Calling** | 没有使用 LLM 的工具调用（如 `tools` 参数），全部是 prompt 提示输出 JSON |
| ⛔ **OpenAI API** | 使用的是阿里云 DashScope（通义千问），不是 OpenAI |
| ⛔ **AST 解析器** | 没有解析代码的抽象语法树，文件内容作为纯文本发给 LLM |
| ⛔ **代码分析器** | 没有 SonarQube、ESLint、Pylint 等代码分析工具 |
| ⛔ **自动化 Agent 框架** | 没有 LangChain Agent、AutoGPT、CrewAI 等 AI Agent 框架 |

---

## 二、项目组件数量统计

### Skills（技能模块）

| # | 技能名称 | 文件 | 职责 | 行数 |
|---|---|---|---|---|
| 1 | **LogAnalyzer** | `cicd_agent/skills/log_analyzer.py` | 分析构建日志 → 结构化错误信息 | ~150 |
| 2 | **DependencyScanner** | `cicd_agent/skills/dependency_scanner.py` | 扫描依赖文件 → 检测过时/CVE | ~180 |
| 3 | **FixGenerator** | `cicd_agent/skills/fix_generator.py` | 根据失败分析 → 生成代码修复 | ~260 |
| 4 | **PRManager** | `cicd_agent/skills/pr_manager.py` | 创建 GitLab MR（含降级） | ~220 |
| 5 | **RollbackAgent** | `cicd_agent/skills/rollback_agent.py` | 监控部署健康 → 自动回滚 | ~200 |

**Total: 5 Skills**

---

### Agents（代理/编排器）

| # | 名称 | 文件 | 职责 | 说明 |
|---|---|---|---|---|
| 1 | **Orchestrator** | `cicd_agent/agent/orchestrator.py` | 协调所有 Skill，编排自愈流程 | 系统唯一"大脑" |

**Total: 1 Agent**

> 说明：本项目使用的是**单一 Agent 架构**。Orchestrator 是唯一的 Agent，它实例化并调用 5 个 Skill 类。这些 Skill 不是独立的 Agent，而是普通的 Python 类（对象）。项目名称中的 "Agent" 是概念层面的，不是指 multi-agent 框架中的 autonomous agent。

---

### MCP（Model Context Protocol）

| 连接数 | 使用场景 | 说明 |
|---|---|---|
| **0** | 无 | 本项目没有使用任何 MCP 服务器或工具 |

**Total: 0 MCP Connections**

> 说明：MCP 是 Anthropic 提出的 AI 工具协议。本项目使用通义千问 DashScope API，不走 MCP 协议，所有功能通过直接代码调用实现。

---

### Tool Calls（LLM 工具/函数调用）

| 调用类型 | 数量/次 | 说明 |
|---|---|---|
| **LLM Tool Calling** | **0 次** | 没有使用 LLM 的 `tools` / `functions` 参数 |

> 说明：本项目虽然依赖 LLM，但使用的是 **Prompt Engineering** 方式让 LLM 输出 JSON，再通过正则解析。这不是 Tool/Function Calling。行业内说的 "Tool Call" 特指 LLM SDK 中的 `tools=[...]` 或 `functions=[...]` 参数，模型自主决定调用哪个工具。

---

### LLM 调用次数（一次性自愈周期内）

在一个完整的 `handle_pipeline_failure()` 周期中，LLM 被调用的次数：

```
Step 1: LogAnalyzer.analyze()
  └── 1 次 predict_json()        ────────── 1 次 LLM 调用

Step 2a: DependencyScanner (可选，仅 DEPENDENCY_ERROR)
  └── 每个依赖文件 1 次 predict_json()    ── 0~6 次 LLM 调用

Step 2b: FixGenerator
  └── 1 次 predict()             ────────── 1 次 LLM 调用
```

**典型场景 LLM 调用次数：**

| 场景 | LLM 调用次数 |
|---|---|
| CODE_ERROR + 有 repo | 2 次（分析 + 修复） |
| DEPENDENCY_ERROR + 有 repo | 3~5 次（分析 + 1~3 个依赖文件扫描 + 修复） |
| ENV_ERROR | 1 次（仅分析，然后跳过） |
| 最坏情况 | 8 次（分析 + 6 个依赖文件 + 修复） |

**Total: 2~8 LLM calls per healing cycle**

---

### 总结一览表

| 分类 | 数量 |
|---|---|
| **Skills** | **5** (LogAnalyzer, DependencyScanner, FixGenerator, PRManager, RollbackAgent) |
| **Agents** | **1** (Orchestrator) |
| **MCP Connections** | **0** |
| **LLM Tool/Function Calls** | **0** (使用 Prompt Engineering 替代) |
| **LLM API Calls (per cycle)** | **2~8** |
| **Git HTTP Endpoints** | **1** (FastAPI webhook) |
| **FastAPI Routes** | **3** (health, webhook, manual trigger) |
| **CLI Subcommands** | **4** (serve, run, analyze, scan) |
| **测试文件** | **6** (对应 5 Skills + 1 Orchestrator) |
| **第三方库依赖** | **~10** (详见 pyproject.toml) |

---

## 三、架构特点总结

1. **Skill 模式**：每个 Skill 是一个独立的类，有清晰的输入/输出 Pydantic 模型，可单独测试、单独调用（CLI 可直接调用 analyze 和 scan）
2. **链式编排**：Orchestrator 按 L-A-D-P-M 顺序串联（分析→路由→修复→MR→监控）
3. **LLM 作为推理引擎**：LLM 承担了日志分析、依赖分析、代码修复三个核心决策环节
4. **无需特殊工具**：整个系统只用标准库 + LLM SDK + GitLab SDK，零特殊框架
5. **优雅降级**：GitLab API 不可用时，修复内容保存本地；LLM 调用失败时，返回 fallback 结果
6. **单 Agent 架构**：与 multi-agent 框架不同，这里只有一个编排器直连所有 Skill 类

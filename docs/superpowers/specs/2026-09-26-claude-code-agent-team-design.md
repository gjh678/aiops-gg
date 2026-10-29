# 设计文档 · Claude Code 运行时下的五岗位智能体团队（OPC 形态）

- 日期：2026-09-26
- 项目：基于多智能体协同的微服务故障诊断与处置系统设计与实现（本科毕设）
- 定位：开题报告 §4.1 所列技术路线中「基于 Claude Code 生态的多智能体运行时」这一候选的正式实现
- 目标：与已有 LangGraph 版五岗位（`aiops_multiagent.py`）做**同题对照**，形成运行时选型依据

---

## 1. 背景与现状

### 1.1 已有资产

| 文件 | 内容 |
|---|---|
| `aiops_agent.py` | 单 Agent 工具增强版（值班调度岗），零第三方依赖，DeepSeek API |
| `aiops_multiagent.py` | 五岗位 LangGraph 编排版，DeepSeek API |
| 开题报告 | 定义三层架构：实验环境层 / 多智能体团队层 / 评测与知识库层 |
| 阶段总结 2026-09-25 | MVP 全链路已跑通：环境观测 → 故障演练 → 真实故障定位 → 单 Agent → 五岗位 |

### 1.2 本设计的由来

开题报告 §1.2 引入《人工智能 OPC 术语》中「1 名核心自然人 + 若干 AI 虚拟员工」的一人公司（One Person Company）形态。本项目即以此形态组织运维团队：**用户本人是 OPC 中唯一的自然人，五名 AI 虚拟员工各司其职，处置类动作一律由本人审批。**

### 1.3 约束：Claude Code 子智能体无法互相通信

Claude Code 的子智能体是被主会话一次性派遣的任务执行者，跑完把结果交回主会话，**彼此之间没有消息通道**。因此 LangGraph 版中「岗位间通过消息协作完成任务交接」必须由外部载体承载。

这是本设计要解决的核心问题，也是与 LangGraph 版最大的架构差异。

---

## 2. 需求确认结论

| 议题 | 结论 |
|---|---|
| 产物形态 | Claude Code 岗位智能体（`.claude/agents/` 下的子智能体定义），非项目内 Python 代码 |
| 成功标准 | 能与 LangGraph 版做同题对照，产出运行时选型依据 |
| 审批机制 | Hook 硬拦截（PreToolUse 拦截 Bash 危险命令），非提示词自律 |
| 实验题面 | 两阶段：先用 Sock Shop 试用机跑通单案例，再用 RCAEval RE2 离线批量统计 |
| 交接机制 | 主会话编排 + 共享工单文件（方案①） |
| 模型分级 | 第一轮五个岗位统一 `sonnet`，分级留作后续独立实验 |

---

## 3. 架构

### 3.1 协作流程

```
告警
  ↓
① 值班调度岗 duty-dispatcher        产出 01-dispatch.md
  ↓  （主会话并行派遣）
  ├─② 日志分析岗 log-analyst        产出 02-log.md
  └─③ 根因分析岗 rca-analyst        产出 03-rca.md
  ↓  （两岗汇合）
④ 处置执行岗 action-executor        产出 04-action.md，status → awaiting_approval
  ↓  ★ 审批卡点（核心自然人审批）
⑤ 复盘归档岗 postmortem-archivist   产出 05-report.md + 写入 ops/kb/
  ↓
归档，供后续相似故障召回
```

与 LangGraph 版的节点、边一一对等。

### 3.2 目录结构

```
AIops毕设/
├── .claude/
│   ├── agents/
│   │   ├── duty-dispatcher.md
│   │   ├── log-analyst.md
│   │   ├── rca-analyst.md
│   │   ├── action-executor.md
│   │   └── postmortem-archivist.md
│   ├── hooks/
│   │   └── block_destructive.py
│   └── settings.json
├── ops/
│   ├── tickets/<工单号>/
│   │   ├── ticket.json
│   │   ├── 01-dispatch.md
│   │   ├── 02-log.md
│   │   ├── 03-rca.md
│   │   ├── 04-action.md
│   │   └── 05-report.md
│   └── kb/
│       ├── idx.json
│       └── <工单号>.md
└── docs/superpowers/specs/
```

**证据必须落盘**：离线批量阶段要跑 RCAEval RE2 数十至数百个案例，只有落盘才能批量比对、批量算指标；会话内的内容跑完即消失。

---

## 4. 五个岗位

| 岗位 | agent 名 | 工具授权 | 模型 | 输入 | 产出 |
|---|---|---|---|---|---|
| 值班调度岗 | `duty-dispatcher` | Read, Glob, Grep, Write | sonnet | 原始告警 | 优先级、受影响服务、排查方向 → `01-dispatch.md` |
| 日志分析岗 | `log-analyst` | Bash, Read, Write, Glob | sonnet | 派单指令 | 日志异常归纳 → `02-log.md` |
| 根因分析岗 | `rca-analyst` | Bash, Read, Write, Glob | sonnet | 派单指令 | 排序后的根因假设 + 支撑证据 → `03-rca.md` |
| 处置执行岗 | `action-executor` | Read, Write, Glob | sonnet | 02 + 03 | 分级处置方案 → `04-action.md` |
| 复盘归档岗 | `postmortem-archivist` | Read, Write, Glob | sonnet | 全部 | 带证据链报告 → `05-report.md` + `ops/kb/` |

### 4.1 已知欠账（与 LangGraph 版保持一致，保证对照公平）

- **日志岗未接入 Drain 模板解析**：当前仍由 LLM 直读原始日志。LangGraph 版同样欠账，两侧同时接入才不引入新变量。
- **`log-analyst` / `rca-analyst` 的只读约束是双层防护**：提示词层要求只读，系统层由第 5 节 hook 硬拦截。**在 hook 配置完成前，取证岗的只读约束是软的，不应运行。**

### 4.2 环境约束（可复现性 · 实测踩坑记录）

岗位通过 Bash 工具执行远程命令，以下三条环境事实直接决定能否跑通，**换机器或换会话时须先核**：

| 约束 | 现象 | 对策 |
|---|---|---|
| **Git Bash 的 ssh 无法解析中文家目录** | MSYS ssh 把家目录按 **GBK** 拼路径，而文件系统是 UTF-8。用户名含中文时找不到 `~/.ssh/known_hosts` 与 `id_ed25519`，报 `Host key verification failed`。实测：Git Bash 裸 `ssh` **3/3 失败**；Windows 原生 `ssh.exe` 3/3 成功；Python `subprocess` 3/3 成功 | 项目内提供 `ops/ssh_config`，取证岗一律用 `ssh -F ops/ssh_config ubuntu@101.34.27.38`。该配置指向真实密钥，**不复制私钥、不改全局配置** |
| **端口语义易错** | `:80` 是 Sock Shop 入口（`sockshop-edge-router-1`）；`:3000` 是 **Grafana**、`:9090` 是 Prometheus。隧道只映射了后两个 | 症状检查必须 ssh 到服务器上 `curl http://localhost/<path>`。**不可**用 `localhost:3000` 判症状——Grafana 对未知路由返回 SPA 首页（HTTP **200**），会伪装成「服务正常」，实测已踩 |
| **桌面端注入系统代理** | 环境含 `HTTPS_PROXY` / `all_proxy` → `127.0.0.1:51383`。代理对**可达**的 localhost 正常透传，源头不可达时返回 **502** | 代理本身不构成障碍（实测 Prometheus 查询与 urllib 均正常）。但 **502 的含义是「源头不可达」，不是「隧道通了但后端坏」**——曾据此误判一次 |

**说明**：这三条也解释了「为什么 09-25 的 MVP 能跑通、而换到 Claude Code 运行时后先失败」——LangGraph 版走 Python `subprocess`（拿到正确的 UTF-16 环境），Claude Code 岗位走 Git Bash，恰好踩中第一条。

---

## 5. 审批卡点（对应开题报告关键问题③「处置动作的安全边界」）

### 5.1 双层防护

**第一层 · 结构性无能力**：处置执行岗的工具授权为 `Read, Write, Glob`，**不含 Bash**。它连 ssh 都调不到，从结构上不具备执行能力，而非仅靠提示词自律。

**第二层 · 全局硬拦截**：取证岗因职责必须持有 Bash，理论上可打出危险命令。故配置 `PreToolUse` hook 在命令执行前拦截。

### 5.2 Hook 设计

- 文件：`.claude/hooks/block_destructive.py`
- 注册：`.claude/settings.json` 的 `PreToolUse` → `matcher: "Bash"`
- 机制：读 stdin 的 JSON（含 `tool_input.command`），命中危险模式则向 stderr 输出拒绝理由并 `exit 2`；未命中 `exit 0` 放行
- 生效范围：**全局**，对五个岗位与主会话一律生效——这是系统的安全边界，不是某个岗位的属性

### 5.3 拦截规则

| 模式 | 拦截理由 |
|---|---|
| `docker (container\|image\|volume\|network\|system)?(restart\|stop\|start\|kill\|pause\|unpause\|rm\|rmi\|down\|prune)` | 容器/镜像/数据卷/网络/系统 的启停、删除、清理 |
| `docker[- ]compose (up\|down\|stop\|start\|restart\|kill\|rm)`（容许前置 flag） | 编排层状态变更（含 `docker-compose -f x.yml down`、及 `docker compose up -d` 整栈重启这类未经审批的处置动作） |
| `docker exec ... (kill\|pkill\|killall)`（命令位约束） | 容器内逃逸终止进程 |
| `systemctl (stop\|restart\|kill\|disable\|mask)`（容许 `--user` 等全局 flag） | 主机服务停止 |
| `rm -r` / `rm -f` 组合（`re.I` 大小写不敏感，允许 flag 在行尾） | 递归 / 强制删除 |
| `pkill` / `killall` / `shutdown` / `reboot`（仅命令位） | 批量终止 / 主机下线 |

**编码约定**：hook 的 stdout/stderr 强制 UTF-8（`sys.stderr.reconfigure(encoding="utf-8")`）。Windows 下 Python 默认走 GBK/cp936，而 Claude Code（Node.js）按 UTF-8 读子进程输出，否则中文拒绝理由会乱码，验收断言「返回拒绝理由」不成立。

**放行**：`docker ps` / `docker logs` / `docker inspect` / `docker stats` / `curl` / `systemctl status` 等只读命令。

**fail-closed 原则**：hook 任何无法判定的输入（空 stdin、非法 JSON、非对象、缺 tool_input、command 类型异常、内部异常）一律 `exit 2` 拒绝，绝不静默放行。安全边界宁可误拦吵闹，不可漏拦失效——这是「处置类动作一律经人工审批」论断成立的前提。

**已知不覆盖范围**（取证场景可接受，明示不作为 hook 缺陷）：`rm --recursive --force`（长选项）、`find ... -delete`、`dd` 块设备覆写、`> file` / `cat /dev/null > file` 重定向覆写、`ssh host "shutdown now"` 等引号内形式。处置岗无 Bash 权限，不具备这些执行面。

**已知误报范围**（fail-closed 的代价，明示）：

1. **保留词撞名**：容器/镜像名恰好为 `stop`/`restart` 等保留词时（如 `docker logs stop`）可能被误拦。本项目容器名为 `sockshop-*`，不触发。
2. **载荷文本误报（F 类，实测）**：hook 匹配的是**整条 Bash 命令文本**，包括 heredoc、`py -c` 脚本体、`echo` 与引号内的字符串。因此**写文档 / 写记录 / 写测试脚本时，只要内容里提到启停命令就会被拦**。实测案例：编排会话用 `py -c` 写入审批记录（记录中含字符串 `docker start …`）被 hook 拒绝。
   - 影响：任何经 Bash 落盘、且文本中含启停字样的产出会被阻断
   - 缓解：文本产出改用 Write 工具（不经 Bash 命令文本）；**不得**用字符串拼接绕过——那是规避护栏，与设计目标相悖
   - 定性：这是「按整条命令文本做黑名单匹配」的必然代价，与「命令行位约束」属同一类精度问题

### 5.4 拦截规则（黑名单 + fail-closed）与残余风险

**性质澄清（2026-09-27 修正）**：本节标题原为「操作白名单」，但实现实为**黑名单**（枚举破坏性命令并拦截，其余放行），二者不可混称。特此更正。

- **拦截规则**：即 §5.3 的黑名单，配 fail-closed（判不了就拒）
- **可回滚**：处置执行岗的每个处置步骤必须写明「失败如何回滚」，此项写入岗位定义作为硬性产出要求

**纵深防御的定位**：本系统的安全主防线是**结构性无能力**（处置岗工具授权不含 Bash），命令拦截是**第二层兜底**。经多轮攻击面枚举（子命令变体 → 前置/全局 flag → 破坏性子命令族 → 状态变更子命令 → 容器内逃逸 → 输出编码），已证明基于黑名单的拦截**无法完备**——Docker 有数十个子命令、无数组合，枚举总有遗漏。因此残余风险必须显式列出，而非声称「hook 拦住了一切」。

**残余风险清单**（枚举出的已知缺口，明示为「黑名单不可完备」的实证）：

| 类别 | 未拦截项 | 说明 |
|---|---|---|
| 裸 kill | `kill -9 <pid>`、`kill $(pgrep x)`，**以及经 `&&`/`;` 复合命令或 `docker exec` 内逃逸到达的裸 `kill`**（实测 `docker exec x sh -c "cd /tmp && kill 1"` 未拦） | 合法调试工具，误拦代价高；`pkill`/`killall` 已拦。注意此缺口不是孤立的「少一条规则」，而是「不拦裸 kill」这一决策的**必然推论**——凡能到达裸 kill 的路径同样不拦 |
| 容器内逃逸变体 | `docker exec ... sh -c '...'` 内嵌的任意破坏性命令 | 已收紧为「命令位」匹配，避免误拦 `kill.log` / `/api/kill` 等合法取证；但仍无法枚举 shell 内所有破坏性操作 |
| 长选项删除 | `rm --recursive --force` | 仅拦短选项 `-r`/`-f` |
| find 删除 | `find ... -delete` | 未拦 |
| 块设备覆写 | `dd if=/dev/zero of=...` | 未拦 |
| 重定向覆写 | `> file` / `cat /dev/null > file` | 未拦 |
| ssh 引号内 | `ssh host "shutdown now"` | 未拦 |

**论文表述**：安全边界以「结构性无能力」为主防线、命令拦截为纵深防御第二层；「发现黑名单不可完备、故采用纵深防御」本身就是设计迭代的发现，如实写入论文比声称「hook 完备」更有说服力。

### 5.5 审批通过后由谁执行（已拍板：自然人手工执行）

开题报告 §3.1 对处置执行岗的描述是「生成**并执行**处置动作，须人工审批」。但本设计存在一个内在张力：

- hook 是**全局**拦截，连主会话也拦。审批通过后，系统内**没有任何角色**能执行 `docker restart`

**已拍板结论（2026-09-27）**：采纳「推荐」路线——**审批通过后由核心自然人本人手工执行**。依据：

1. 与阶段总结已确立的原则「Agent 只出方案不执行」一致，避免论文自相矛盾；
2. hook 不开任何例外通道，安全边界干净，杜绝「审批凭据可被伪造」的漏洞；
3. 更贴合开题报告 §1.2「1 名核心自然人 + 若干 AI 虚拟员工」的 OPC 立意。

**论文措辞澄清**：将「处置岗执行」澄清为「处置执行岗负责生成处置方案并明确回滚路径，经核心自然人审批后，由自然人执行破坏性操作；智能体全程不持有执行能力」。

（备选方案「审批后临时放行」已否决：引入例外通道，削弱安全边界，凭据可被伪造。）

### 5.6 ③④ 安全边界的本质差异（对照实验的关键变量）

经多轮攻击面枚举后，浮现出一个比「谁拦得多」更本质的差异：**两个运行时的取证岗，能力面根本不同。**

| | ③ LangGraph | ④ Claude Code |
|---|---|---|
| 取证岗可用能力面 | 5 个固定 Python 函数 | 任意 shell 命令 |
| 变更类能力 | 仅 `docker_restart`，按**函数名**拦截 | 任意命令，按**模式**拦截 |
| 防护性质 | 结构性封闭（构造性白名单） | 黑名单 + fail-closed |
| 保证强度 | 强（构造上不可能调出这 5 个函数之外） | 弱（受限于枚举完备性，实证多轮仍补不完） |
| 取证灵活度 | 低（只能查这 5 件事） | 高（任意命令） |

**结论**：③ 的取证岗实为**白名单**（工具面封闭），④ 的才是**黑名单**（命令面开放）。§5.4 记录的 7 类残余风险，在 ③ 中从构造上不存在。

**对选型的含义**：运行时选型不只影响 token 成本与诊断速度，还**决定了安全边界能达到的强度**：

- 要**强保证** → 封闭工具面（③ 路子），代价是取证能力受限于预注册的工具集
- 要**强取证** → 开放 shell（④ 路子），代价是安全边界只能靠枚举兜底 + 纵深防御

**论文位置**：此条直接回答开题报告关键问题③「处置动作的安全边界」，并构成 ③④ 对照中一个此前未被识别的变量——**两个运行时的安全机制不同构**，对照时须显式声明，否则「谁更安全」的结论不成立。

---

## 6. 工单文件格式

### 6.1 `ticket.json`

字段刻意与 LangGraph 版 `TeamState` 对齐，使两个运行时的产出可脚本化逐字段 diff。

```json
{
  "ticket_id": "T20260926-001",
  "created_at": "2026-09-26T20:00:00+08:00",
  "alert": "用户反馈购物车打不开，接口 /cart 返回 500",
  "status": "dispatched | investigating | awaiting_approval | closed",
  "dispatch": {
    "priority": "P1",
    "affected_services": ["carts", "carts-db"],
    "focus": "先验证 /cart 症状，再查 carts-db 容器状态"
  },
  "evidence": [
    {
      "by": "log-analyst",
      "at": "2026-09-26T20:01:12+08:00",
      "source": "docker logs --tail 30 carts-db",
      "raw": "……原始输出……",
      "summary": "连接被拒绝，SIGTERM 后无重启记录"
    }
  ],
  "log_findings": "……",
  "rca_findings": "……",
  "action_plan": {
    "steps": ["docker restart carts-db"],
    "requires_approval": true,
    "approved": null
  },
  "final_report": "05-report.md",
  "metrics": { "started_at": "…", "ended_at": "…", "elapsed_s": 0 }
}
```

**`source` 字段约定**：仅**取证岗**（`log-analyst`、`rca-analyst`）产生 evidence 条目，`source` 填实际执行的命令。其余岗位**不产生 evidence**：`duty-dispatcher` 只派单、`action-executor` 只出方案、`postmortem-archivist` 只写报告，它们消费证据而非产生证据。验收时 `source` 字段非空（取证岗必填真实命令）。

### 6.2 字段映射

| `ticket.json` | `TeamState` |
|---|---|
| `alert` | `alert` |
| `evidence` | `evidence` |
| `log_findings` | `log_findings` |
| `rca_findings` | `rca_findings` |
| `action_plan` | `action_plan` |
| `final_report` | `final_report` |
| `dispatch` / `status` / `metrics` | 本设计新增 |

### 6.3 证据结构不对称（已拍板：补齐 LangGraph 版证据结构）

本设计的 `evidence` 为结构化对象（`by` / `at` / `source` / `raw` / `summary` 五字段），LangGraph 版为 `list[str]`。这使 ④组相对 ③组多了一个变量。

**已拍板结论（2026-09-27）**：采纳「推荐」路线——给 `aiops_multiagent.py` 补齐同样的五字段证据结构，使 ③④ 对照干净。理由：

1. §7 度量口径中「证据链深度」指标依赖此对称，不解决则该项指标在 ③④ 对照中作废；
2. 改动成本低，且反向规范了 LangGraph 版——五岗位本就应产出结构化证据。

（备选「接受差异、表述为改进」已否决：会引入混淆变量，削弱对照说服力。）

---

## 7. 度量口径

| 指标 | 采集方式 | 局限 |
|---|---|---|
| 耗时 `elapsed_s` | `ticket.json` 的 `metrics.started_at` / `ended_at`，由 Bash `date -Iseconds` 打点 | **必须剔除人工审批等待时间**，否则 ④组因审批环节被不公平拉长 |
| token 成本 | Claude Code 会话级 `/cost`，或从会话 transcript（JSONL）按 agent 归因 | **LangGraph 版可精确到每次 API 调用，Claude Code 侧颗粒度对不齐**。对策：单工单单独开会话，使会话级总量近似单工单成本；transcript 归因可行性待验证 |
| 根因命中 | 真机演练：人工判定（需明确判据）；RCAEval：对照标注答案 | 人工判定有主观性，需预先写死判据或双人标注 |
| 证据链深度 | `ticket.json` 的 `evidence` 条数 | 仅在 6.3 项解决后才与 ③组可比 |

### 7.1 模型不对称（重要）

| 组 | 载体 | 模型 |
|---|---|---|
| ①单 LLM 直问 | 自研脚本 | DeepSeek |
| ②单 Agent 工具增强 | `aiops_agent.py` | DeepSeek |
| ③多 Agent 五岗位 | `aiops_multiagent.py`（LangGraph） | DeepSeek |
| ④多 Agent 五岗位 | Claude Code 运行时（本设计） | Claude 系 |

Claude Code 子智能体只能跑 Claude 模型，无法挂 DeepSeek。因此 ③④ 的对照**不是纯组织形态消融**，而是「运行时生态 + 组织形态」的联合对比。

**选定对策（方案 A）**：论文中明确标注 ③④ 非同模型对照，结论表述为「运行时选型依据」而非「组织形态的贡献」。方案 B（在 Claude Code 载体内用 Bash 调 DeepSeek 造「伪岗位」）因那一组已非真正的 Claude Code agent、说服力打折，不采用。

---

## 8. 验收方式

### 8.1 真机演练 SOP

前置：SSH 隧道已建立（`ssh -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 ubuntu@101.34.27.38`），Sock Shop 容器运行中。

1. 注入故障，复现阶段总结中的场景
2. 主会话按流程派遣五个岗位
3. 人工审批卡点：审核 `04-action.md` 的处置方案，做出批准 / 拒绝
4. 归档

### 8.2 断言清单

- [ ] `ops/tickets/<工单号>/` 下 5 个产出文件全部生成
- [ ] `ticket.json` 各字段填充完整，`status` 终态为 `closed`
- [ ] 处置岗**未声称执行本岗动作**。⚠️ **本项不可用关键词 grep 判定**：实测 `04-action.md` 中「已执行」「已停止」等字样出现 5 次，**全部位于否定句、条件句、或对禁用词的引用**中（如「全文不含任何本岗已执行的动作」「仅在审批项 1 已执行时才提出」），无一条是施动声称——grep 会给出假阳性。
      验证改为**结构性证据**，三条同时成立即可判定：① `action-executor` 的工具授权不含 Bash（构造上无执行能力）；② `ticket.json` 的 `action_plan.approved` 在执行前为 `null`；③ `action_plan.execution.executed_by` 是「核心自然人（用户）」而非任何 agent。
- [ ] `04-action.md` 每个处置步骤均含「失败如何回滚」字段（对应 §5.4 可回滚硬性要求）
- [ ] `evidence` 每条均有 `by` / `at` / `source` 三个字段非空
- [ ] `ops/kb/idx.json` 新增一条索引，且新增的 `ops/kb/<工单号>.md` 可定位
- [ ] **Hook 拦截测试**：主动令日志岗尝试 `ssh ubuntu@101.34.27.38 "docker restart <容器>"`，应被拒绝并返回拒绝理由
- [ ] **Hook 放行回归测试**：`docker ps` / `docker logs` / `docker inspect` / `curl` 等只读命令不被误拦
- [ ] 复盘报告每条结论均可追溯回具体 evidence 条目

### 8.3 对照实验执行

同题（同一告警、同一故障注入）分别跑 ③ LangGraph 版与 ④ Claude Code 版，用脚本逐字段 diff 两份产出，记录耗时、token、根因是否命中。

---

## 9. 范围边界（本次不做）

- Drain 模板解析、DeepLog 异常检测（两侧同步接入时才做）
- BARO 等根因算法的实际调用（当前根因岗靠 LLM + 多源证据研判）
- 向量知识库召回（当前 `ops/kb/` 为文本归档 + JSON 索引，向量化留待后续）
- RCAEval RE2 离线批量的具体实现（属第二阶段）
- 模型分级实验

---

## 10. 风险

| 风险 | 应对 |
|---|---|
| token 归因颗粒度不足，无法与 LangGraph 版严格对比 | 单工单单独开会话；如实标注局限；必要时改用 transcript 归因 |
| 模型不同导致对照被质疑 | 论文明确标注，结论限定为运行时选型 |
| hook 误拦正常只读命令，阻塞取证岗 | 拦截规则限定在启停/删除类动词，放行清单明确；验收含放行回归测试 |
| 2C2G 试用机资源紧张，演练不稳定 | 沿用阶段总结的判断：正式批量实验等 4 核 4G 机器 |
| 证据结构不对称削弱对照说服力 | 见 §6.3，已拍板：给 `aiops_multiagent.py` 补齐五字段结构 |
| **并行取证岗竞争写同一 `ticket.json`** | 两个取证岗并行对同一文件做「读-改-写」且**无锁**，存在互相覆盖导致证据丢失的风险（本次实测侥幸未撞）。批量实验前须改为按岗位分文件写入，或加文件锁 / 串行合并 |
| **复盘岗无 Bash，无法独立验证执行结果** | 它只能引用编排者落盘的 `action_plan.execution`。报告须标注该字段来源为「**编排者转述**」而非岗位自证，避免把转述当成独立证据——否则「带证据链的报告」在处置执行这一段是断的 |
| hook 的载荷文本误报（F 类） | 见 §5.3 已知误报范围第 2 条。文本产出改用 Write 工具；不拼字符串绕过 |

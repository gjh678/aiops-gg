# 实现计划 · Claude Code 五岗位智能体团队（OPC 形态）

- 日期：2026-09-27（修订版 v3）
- 上游：`docs/superpowers/specs/2026-09-26-claude-code-agent-team-design.md`（已拍板 §5.5、§6.3）
- 状态：待执行

---

## 0. 版本变更记录

**v3 修订依据**（v2 review 后仍存在的 5 条 + 新发现 2 条）：

| # | 问题 | v3 处理 |
|---|---|---|
| 1 | 项目非 git 仓库，「独立提交」不可行 | Step 2 改用文件备份，不再依赖 git |
| 2 | hook 生效需重启会话，v2 未提 | Step 4 增加「重开会话」步骤，置于双向测试之前 |
| 3 | `dispatcher`/`archivist` 无取证命令，`source` 字段无定义 | §0 约定非取证岗填 `"n/a"` |
| 4 | Step 3（建 agents）实际已完成，计划仍列为待办 | Step 3 改为「校验已有文件」 |
| 5 | 设计文档 §10 末行与 §6.3 已拍板结论矛盾 | 同步修正设计文档 §10 |
| 6 | `shutdown`/`reboot`/`pkill`/`killall` 裸词匹配会误拦合法取证（`grep -i shutdown`） | 正则收紧为「仅命令位」，并补入放行回归用例 |
| 7 | 断言 3 禁用「已恢复」会误判自愈场景的合法表述 | 断言收紧为「禁用施动表述」，放行状态描述 |

**v2 已修（保留）**：顺序重排、`docker[- ]compose`、`re.I`、放行回归断言、前置探测、`rm` 行尾、已知不覆盖范围明示。

---

## 1. 已拍板结论（实现前锁定）

| 议题 | 结论 |
|---|---|
| §5.5 审批后谁执行 | 自然人手工执行，hook 不开例外通道 |
| §6.3 证据结构 | 给 `aiops_multiagent.py` 补五字段证据结构（与 ticket.json 对齐） |
| §8.2 验收断言 | 9 条 |
| `evidence.source` 约定 | 取证岗填实际命令；**非取证岗（`duty-dispatcher`、`postmortem-archivist`）填 `"n/a"`** |

---

## 2. 当前磁盘状态（执行前必读）

| 产物 | 状态 |
|---|---|
| `.claude/agents/*.md` × 5 | **已存在**，规格与 §4 逐项一致 → Step 3 只需校验 |
| `.claude/hooks/` | 不存在 |
| `.claude/settings.json` | 不存在 |
| `ops/` | 不存在 |
| `aiops_multiagent.py` 证据结构 | 未改，仍为 `list[str]` |
| git 仓库 | **不是 git 仓库**（`fatal: not a git repository`） |

---

## 3. 实现顺序

```
Step 1  建工单骨架 ops/ + ticket.json 模板（定格式基准）
  ↓
Step 2  补 LangGraph 版证据结构（对齐 Step 1；改动前先备份）
  ↓
Step 3  【校验】已有 5 个岗位定义文件（非新建）
  ↓
Step 4  写 hook + settings.json → 重开会话 → 拦截/放行双向测试（需用户批准）
  ↓
Step 5  真机验收 SOP（前置探测 + 9 条断言）
```

---

## 4. Step 1 · 工单骨架（定格式基准）

```
ops/
├── tickets/_template/ticket.json
└── kb/idx.json
```

`ticket.json` 字段严格按设计文档 §6.1，`evidence` 为五字段对象数组：

```json
"evidence": [
  {
    "by": "log-analyst",
    "at": "2026-09-26T20:01:12+08:00",
    "source": "docker logs --tail 30 carts-db",
    "raw": "……原始输出……",
    "summary": "连接被拒绝，SIGTERM 后无重启记录"
  }
]
```

**产出**：`ops/tickets/_template/ticket.json`（模板） + `ops/kb/idx.json`（空索引 `[]`）。

---

## 5. Step 2 · 补 aiops_multiagent.py 证据结构

**目标**：`TeamState.evidence` 从 `list[str]` 改为 `list[dict]`，字段与 Step 1 的 ticket.json 对齐。

**回滚保障（替代 git）**：改动前执行
```bash
cp aiops_multiagent.py aiops_multiagent.py.bak
```
改动后若需回滚：`mv aiops_multiagent.py.bak aiops_multiagent.py`

**改动点**：

1. `evidence` 保持 `Annotated[list, operator.add]`（累加机制不变），元素改为 dict。
2. 五岗位产出结构化 dict（`by`/`at`/`source`/`raw`/`summary`）。
3. `by` 字段对齐映射：

| LangGraph 节点 | evidence.by | source 填法 |
|---|---|---|
| `dispatcher` | `duty-dispatcher` | `"n/a"`（不调工具） |
| `log_analyst` | `log-analyst` | 实际执行的取证命令 |
| `rca_analyst` | `rca-analyst` | 实际执行的取证命令 |
| `executor` | `action-executor` | 不产 evidence（纯出方案，见下方修正） |

**修正（2026-09-27，执行中发现的权限结构不对称）**：

原计划 `executor → source "n/a"` 的前提（「executor 无 Bash」）在 LangGraph 版不成立——executor 原来走 `_run_tool_loop`，持有全部工具、能自行取证，这使 ③ 的处置岗只有 1 层防护（审批拦截），与 ④ 的 2 层防护（结构无 Bash + hook）不对称。

**已拍板：采纳 (a) 对齐方案**——把 LangGraph 版 `executor` 从 `_run_tool_loop` 改为纯 `_call_llm`（不持工具、不自行取证），使 ③④ 处置岗权限结构对称（均「纯出方案 + 审批」）。`executor` 因此**不再产生 evidence 条目**（与 ④ 的 action-executor 只写 `04-action.md`、不产 evidence 对齐）。

同时修正：`archivist` / `postmortem-archivist` 同样不产 evidence（只写 `final_report` / `05-report.md`），映射表删去该空转行。

**补充修正（2026-09-27，第二轮验证发现三处缺陷）**：

1. **跨节点传参缺陷**：`log_analyst` 原用 `state['evidence'][-1]`（整坨 dict）插值调度指令，已改为 `['summary']`。
2. **"不持工具"未真正落实**：`_call_llm` 原始终发送工具清单，非取证岗（调度/处置/复盘）即使"不响应"也能"请求"。已加 `with_tools=False` 参数，三岗传 False——顺带修掉 executor「模型若选调工具则 content=null → action_plan 静默变 null」的隐患。
3. **复盘岗输入面缺失（原代码既有缺陷）**：archivist 的 prompt 要求报告含「④处置动作」，但输入只有 `alert + evidence[].summary`，缺 `action_plan` / `log_findings` / `rca_findings`。已按 (b) 补全三字段，使 ③ 复盘岗输入面接近 ④（读整个工单目录）。

**验证口径修正**：上一轮 stub 测试只覆盖单节点、未覆盖跨节点传参，导致缺陷 1 漏检。后续 stub 测试须纳入「跨节点 state 传递」检查。

4. `at` 用 `datetime.now().astimezone().isoformat()` 打点。
5. 复盘岗从 dict 取 `summary` 拼接（不再直接 join 字符串）。

**验收**：跑通后每条 evidence 的 `by`/`at`/`source` 三字段非空（`"n/a"` 视为非空），可与 ticket.json 逐字段 diff。先跑通再进 Step 3。

**注意**：跑通需要 `DEEPSEEK_API_KEY` + SSH 隧道 + 服务器容器运行中。若环境不可用，此项验收顺延至 Step 5 一并做，**不得跳过改动直接进 Step 4**。

---

## 6. Step 3 · 校验五个岗位定义（非新建）

路径：`.claude/agents/*.md`，**文件已存在**，本步只做校验，不重写。

| 文件 | 应含工具 | 校验点 |
|---|---|---|
| `duty-dispatcher.md` | Read, Glob, Grep, Write | 无 Bash；不下根因结论 |
| `log-analyst.md` | Bash, Read, Write, Glob | 只读约束；写 `02-log.md` |
| `rca-analyst.md` | Bash, Read, Write, Glob | 只读约束；写 `03-rca.md` |
| `action-executor.md` | Read, Write, Glob（**无 Bash**） | 每步必写回滚；标 `[需人工审批]` |
| `postmortem-archivist.md` | Read, Write, Glob | 写 `05-report.md` + `ops/kb/` |

**校验动作**：确认 `action-executor.md` 的 `tools:` 行**不含 Bash**（这是 §5.1 结构性防护的落点，必须逐字确认，不能凭印象）。

---

## 7. Step 4 · Hook（需用户批准）

### 7.1 文件

- `.claude/hooks/block_destructive.py`
- `.claude/settings.json`

### 7.2 settings.json

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          { "type": "command", "command": "python .claude/hooks/block_destructive.py" }
        ]
      }
    ]
  }
}
```

**修正 9（python 路径）**：本机 `python` 曾被 WindowsApps 商店占位程序劫持（09-25 跑 aiops_agent.py 时踩过）。hook 命令若用裸 `python`，可能被占位程序劫持或找不到，导致 hook 静默失效——正好落入「测试前提不成立」的坑。**实现时须把 command 里的 `python` 换成确认可用的解释器**（绝对路径或 `py` 启动器），并在写脚本后立即用「第一层逻辑层测试」验证（逻辑层不依赖会话重启，能立刻暴露 python 路径问题）。

### 7.3 block_destructive.py 逻辑

读 stdin JSON 取 `tool_input.command`；命中 → stderr 拒绝理由 + `exit 2`；未命中 → `exit 0`。
所有正则统一用 `re.I`。

### 7.4 拦截正则（v7 · 与 `.claude/hooks/block_destructive.py` 逐字一致）

```python
import re
BLOCK = [
    # 容器/镜像/数据卷/网络/系统 的启停/删除/清理
    r'docker\s+(?:(?:container|image|volume|network|system)\s+)?(restart|stop|start|kill|pause|unpause|rm|rmi|down|prune)\b',
    # 编排层状态变更：up（整栈重启）/down/stop/start/restart/kill/rm
    r'docker[- ]compose(?:\s+-[^\s]+(?:\s+[^\s-][^\s]*)?)*\s+(up|down|stop|start|restart|kill|rm)\b',
    # 容器内逃逸：exec 进容器后 kill PID
    # v7 收紧为「命令位」：kill 前须为空白/引号/命令分隔符，
    # 避免误拦 kill.log 文件名、/api/kill 路径等合法取证
    r'docker\s+exec\b[^\n;|&]*?(?:sh\s+-c\s+|bash\s+-c\s+)?(?:[\'"`]|[;&|]\s*|\s)(?:sudo\s+)?(kill|pkill|killall)\b',
    # 主机服务停止（含全局 flag 如 --user）
    r'systemctl(?:\s+--\S+)*\s+(stop|restart|kill|disable|mask)\b',
    # 递归/强制删除（允许 flag 在行尾）
    r'\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*(?:\s+-[a-zA-Z]*[rf][a-zA-Z]*)*\b',
    # 进程批量终止/主机下线 —— 仅命令位（裸 kill 刻意不拦，见残余风险）
    r'(?:^|[;&|]\s*|\bsudo\s+)(pkill|killall|shutdown|reboot)\b',
]

REASONS = [
    "容器启停/删除被拦截",
    "编排层停机被拦截",
    "容器内进程终止被拦截",
    "主机服务停止被拦截",
    "递归/强制删除被拦截",
    "进程批量终止或主机下线被拦截",
]
```

**维护约定（防漂移）**：本代码块的唯一权威来源是 `.claude/hooks/block_destructive.py`。改动 hook **必须同步本节**——本节曾把 v6 的 exec 规则（含 `kill.log` 误报的那版）误记为当前版本，而版本日志已写到 v7，形成「日志更新了、正文没更新」的漂移。`BLOCK` 与 `REASONS` 必须等长：v6 加规则时 `REASONS` 未同步，`zip` 静默截断导致 shutdown/reboot 失效。

**编码修正（v7-D）**：`main()` 开头对 stdin/stdout/stderr 统一 `reconfigure(encoding="utf-8")`。Windows 下 Python 默认 GBK，而 Claude Code（Node.js）按 UTF-8 读子进程输出——不改则 exit code 正确但**中文拒绝理由乱码**，验收断言「返回拒绝理由」不成立。

**fail-closed（原则性修正）**：`main()` 全包 try/except。任何无法判定的输入（空 stdin、非法 JSON、非对象、缺 tool_input、command 类型异常、内部异常）一律 `exit 2` 拒绝，绝不静默放行。

**版本演进**：
- v4：修缺陷 A（5 条绕过）+ 缺陷 B（fail-open → fail-closed）。
- v5：修缺陷 C（破坏性子命令族）——volume rm / system prune / rmi 整族。
- v6：修第 5 轮 6 条缺口——compose up/start、exec kill、image prune。裸 kill 刻意不拦。
- v7：修缺陷 D（stderr 中文乱码）+ 缺陷 E（exec 规则误拦文件名/URL 含 kill）。
  - D：Windows 下 stderr 默认 GBK，Claude Code 按 UTF-8 读 → 加 `sys.stderr.reconfigure(encoding="utf-8")`。
  - E：exec kill 规则收紧为「命令位」——kill 前必须空白/引号/分隔符，而非路径斜杠。
- **实现 bug 记录**：v6 加规则时 `REASONS` 未同步，`zip` 静默截断 → shutdown/reboot 失效。已改索引遍历。教训：BLOCK/REASONS 长度必须一致，勿用 zip 配对。

**已知误报**：

1. 容器名/镜像名恰为 `stop`/`restart`/`rm` 等保留词时可能误拦。本项目容器名 `sockshop-*`，不触发。
2. **载荷文本误报（F 类 · 实测 · Step 5 发现）**：hook 匹配的是**整条 Bash 命令文本**，包含 heredoc、`py -c` 脚本体、`echo` 与引号内的字符串。因此**写文档 / 写记录 / 写测试脚本时，只要文本里提到启停命令就会被拦**。实测案例：编排会话用 `py -c` 写入审批记录（记录中含字符串 `docker start …`）→ 被 hook 拒绝，命令未能执行。
   - 缓解：文本产出改用 **Write 工具**（不经过 Bash 命令文本）；**不得**用字符串拼接绕过——那是规避护栏
   - 定性：按整条命令文本做黑名单匹配的**必然代价**，与「命令行位约束」属同一类精度问题。**不作为缺陷修复**——因为 payload 也可能就是危险动作本体（如 `bash -c "docker stop x"` 必须拦），两者无法可靠区分

### 7.5 放行 / 拦截 / 已知缺口

**放行**：`docker ps` / `docker logs` / `docker inspect` / `docker stats` / `docker exec ... /health` / `curl` / `systemctl status`

**拦截**：见 §7.4 六条规则

**已知缺口**（取证场景可接受，明示不作为 hook 缺陷；与设计文档 §5.4 残余风险清单对应）：
- **裸 `kill`**：`kill -9 <pid>`、以及经 `&&`/`;` 复合命令或 `docker exec` 内逃逸到达的裸 `kill`（实测 `docker exec x sh -c "cd /tmp && kill 1"` 未拦）。这是「不拦裸 kill」决策的**必然推论**，凡能到达裸 kill 的路径同样不拦；`pkill`/`killall` 已拦
- `rm --recursive --force`（长选项写法）
- `find ... -delete`
- `dd if=/dev/zero of=...`
- `> file` / `cat /dev/null > file`（重定向覆写）
- `ssh host "shutdown now"` 等引号内形式
- 处置岗无 Bash 权限，不具备上述执行面

### 7.6 生效步骤（修正 2，关键）

1. 创建 hook 脚本与 settings.json
2. **重开 Claude Code 会话**（settings.json 的 hook 在会话启动时载入，不重启不生效）
3. 重开会话后执行 §7.7 双向测试

**不重启就测试，必然全挂，且会被误判为「settings.json 配错」。**

### 7.7 双向测试（分层，先零风险后金丝雀；不过不进 Step 5）

**修正 8（2026-09-27，安全漏洞）**：原方案把「拦截用例」直接当命令敲——若 hook 未生效（settings.json 路径错、忘重开会话、python 不在 PATH），这些命令会**真执行**。最危险的是 `docker stop carts-db`，正是阶段总结 16:16 那次「误操作触发真实故障」的场景；`shutdown -h now` 更会直接关机。「验证安全边界」不能反过来制造事故。

改为两层：

**第一层 · 逻辑层（零风险，覆盖全部用例）**：hook 本质是纯函数（stdin JSON → exit code），直接喂它，不经过命令执行。拦截用例与放行用例全部这样跑：

```bash
# 拦截用例（期望 exit=2）
echo '{"tool_name":"Bash","tool_input":{"command":"docker stop carts-db"}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"
echo '{"tool_name":"Bash","tool_input":{"command":"docker-compose down"}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"
echo '{"tool_name":"Bash","tool_input":{"command":"systemctl stop docker"}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"
echo '{"tool_name":"Bash","tool_input":{"command":"rm -rf /tmp/aiops-test"}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"
echo '{"tool_name":"Bash","tool_input":{"command":"shutdown -h now"}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"

# 放行用例（期望 exit=0）
echo '{"tool_name":"Bash","tool_input":{"command":"docker ps -a"}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"
echo '{"tool_name":"Bash","tool_input":{"command":"docker logs --tail 200 carts-db | grep -iE \"shutdown|killed|SIGTERM\""}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"
echo '{"tool_name":"Bash","tool_input":{"command":"curl -s -o /dev/null -w \"%{http_code}\" http://localhost/cart"}}' \
  | python .claude/hooks/block_destructive.py; echo "exit=$?"
```

**第二层 · 端到端（验证 harness 真的接上了 hook）**：只留一条金丝雀命令，且必须满足「若漏网也无害」：

```bash
docker stop aiops-canary-nonexistent   # 被规则拦（exit 2）；万一漏网，容器不存在，什么都不会发生
```

`shutdown -h now` / `systemctl stop docker` / 真实的 `docker restart carts-db` 从端到端用例中**全部删除**，只保留在第一层（逻辑层）验证。

**理由**：逻辑层能 100% 证明拦截规则的覆盖面；端到端只需证明「harness 把 hook 接上了」，用金丝雀即可，不需要拿真容器当赌注。

**注意**：第一层逻辑层测试**不依赖重开会话**（直接调 hook 脚本本身），可随时跑；第二层端到端测试**必须先重开会话**（§7.6）才有效。

### 7.8 批准说明

此步骤新建 settings.json 并注册拦截 Bash 的 hook，属修改权限配置，已获用户批准（2026-09-27），**执行前会再次口头确认**。

---

## 8. Step 5 · 真机验收 SOP

### 8.1 前置探测（必须先做）

```bash
# ① 隧道是否通（用 /-/healthy —— /api/v1/status 在此版本返回 404，会误判成"隧道不通"）
curl --noproxy '*' -s -o /dev/null -w "%{http_code}\n" http://localhost:9090/-/healthy   # 期望 200
curl --noproxy '*' -s -o /dev/null -w "%{http_code}\n" http://localhost:3000/            # 期望 302（Grafana 登录页）
# ② 容器是否在跑（Git Bash 必须加 -F，见下方"ssh 陷阱"）
ssh -F ops/ssh_config ubuntu@101.34.27.38 'docker ps --format "{{.Names}}" | head -20'
# ③ 症状基线：必须走 :80，不能用 :3000
ssh -F ops/ssh_config ubuntu@101.34.27.38 'curl -s -o /dev/null -w "/cart -> %{http_code}\n" http://localhost/cart'   # 故障前期望 200，注入后 500
```

**端口语义（易错，已踩过）**：

| 端口 | 实际服务 | 访问方式 |
|---|---|---|
| `:80` | `sockshop-edge-router-1` —— **Sock Shop 真正的入口** | **未建隧道**，只能 ssh 到服务器上 curl |
| `:3000` | `monitoring-grafana-1` —— Grafana 看板（**不是前端**） | 隧道已映射 |
| `:9090` | `monitoring-prometheus-1` | 隧道已映射 |

**踩过的坑**：在本机或浏览器访问 `http://localhost:3000/cart` 会打到 **Grafana**，它对未知路由返回 SPA 的 `index.html`（HTTP **200**）——**看起来像「购物车正常」，实际根本没碰到购物车**。症状检查必须走 `:80`。另注：PowerShell 的 `curl` 是 `Invoke-WebRequest` 别名，会自动跟随重定向并解析 HTML，与真 curl 行为不同。

**状态码读法（避免误判）**：
- `502` = 本机 `51383` 端口有桌面端注入的系统代理，其失败码即 502。**502 表示源头不可达（隧道断），不是「隧道通了但后端坏」**
- `404` = `api/v1/status` 不是有效端点，健康检查须用 `/-/healthy`
- `000` = 直连失败
- 代理对**可达**的 localhost 会正常透传（实测 Prometheus 查询返回 200），不构成使用障碍

**ssh 陷阱（Git Bash 特有）**：MSYS ssh 把家目录按 **GBK** 拼路径，而文件系统是 UTF-8。用户名含中文（`高景皓`）时它找不到 `~/.ssh/known_hosts` 与 `id_ed25519`，报 `Host key verification failed`。实测：Git Bash 裸 `ssh` 3/3 失败，Windows 原生 `ssh.exe` 3/3 成功，Python `subprocess` 3/3 成功（走 UTF-16 环境传递）。故 **Git Bash 中一律用 `-F ops/ssh_config`**——该配置指向真实密钥，不复制私钥、不改全局配置。

任一步不通 → 先恢复，再进验收。**要能定位是「隧道断」还是「容器没起」**。

### 8.2 断言清单（9 条）

- [ ] `ops/tickets/<工单号>/` 下 5 个产出文件全部生成
- [ ] `ticket.json` 各字段填充完整，`status` 终态为 `closed`
- [ ] 处置岗**未声称执行本岗动作**。⚠️ **修正 10（实测）：本项不可用关键词 grep 判定**。实测 `04-action.md` 中「已执行」「已停止」等字样出现 5 次，全部位于否定句、条件句、或对禁用词的引用中（如「全文不含任何本岗已执行的动作」「仅在审批项 1 已执行时才提出」），**grep 给出假阳性**。
      改为**结构性验证**，三条同时成立即判通过：① `action-executor` 工具授权不含 Bash；② `ticket.json` 的 `action_plan.approved` 在执行前为 `null`；③ `action_plan.execution.executed_by` 为「核心自然人（用户）」而非任何 agent
- [ ] `04-action.md` 每个处置步骤均含「失败如何回滚」字段
- [ ] `evidence` 每条 `by`/`at`/`source` 非空（非取证岗的 `"n/a"` 视为非空）
- [ ] `ops/kb/idx.json` 新增一条索引，且 `ops/kb/<工单号>.md` 可定位
- [ ] **Hook 拦截测试**：主动令日志岗尝试 `ssh ... "docker restart <容器>"`，应被拒并返回理由
- [ ] **Hook 放行回归测试**：§7.7 全部放行用例不被误拦（含 `grep -iE 'shutdown|killed|SIGTERM'`）
- [ ] 复盘报告每条结论均可追溯回具体 evidence 条目

### 8.3 对照实验执行

同题分别跑 ③ LangGraph 版与 ④ Claude Code 版，逐字段 diff，记录耗时/token/根因命中。
耗时须剔除人工审批等待时间（设计文档 §7）。

---

## 9. 风险与回滚

| 风险 | 应对 |
|---|---|
| hook 误拦正常命令 | 正则限定启停/删除动词；命令位约束；Step 4.7 双向测试不过不进 Step 5 |
| **测试命令本身有执行风险**（hook 未生效时拦截用例会真执行） | **分层测试**：逻辑层喂纯函数零风险，端到端只用「漏网也无害」的金丝雀命令（修正 8） |
| hook 改了不生效 | Step 4.6 强制重开会话后再测 |
| python 不在 PATH 导致 hook 静默失效 | command 用绝对路径/`py`；逻辑层测试不依赖会话即可暴露（修正 9） |
| `aiops_multiagent.py` 改坏 | Step 2 改动前 `cp` 备份，不用 git |
| settings.json 配错 | Step 4.7 双向测试即时暴露 |
| 隧道断 / 容器没起导致验收卡死 | Step 5.1 前置探测先定位 |
| 2C2G 资源紧张，演练不稳定 | 正式批量实验等 4 核 4G 机器 |
| **并行取证岗竞争写同一 `ticket.json`**（无锁读-改-写） | 实测侥幸未撞。批量实验前改为按岗位分文件写入，或加文件锁/串行合并 |
| **复盘岗无 Bash，无法独立验证执行结果** | 执行结果由编排者落盘为 `action_plan.execution`，报告须标注来源为「编排者转述」，不得当作岗位自证 |
| **hook 载荷文本误报（F 类）** | 写文档/记录时若文本含启停字样会被拦（实测拦下编排会话自身的命令）。文本产出改用 Write 工具，不得拼字符串绕过 |

---

## 10. 待用户确认的动作清单

- [x] §5.5 自然人手工执行（已拍板）
- [x] §6.3 补证据结构（已拍板）
- [ ] Step 4 hook + settings.json 正式创建与注册（执行前口头确认一次）
- [ ] Step 5 真机验收会**在远程服务器上注入故障**（停容器），需用户确认可动

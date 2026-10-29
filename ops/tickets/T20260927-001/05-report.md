# T20260927-001 复盘报告

- 工单号：T20260927-001
- 标题：购物车 `/cart` 返回 500 —— `carts-db` 容器被显式停止导致级联故障
- 岗位：复盘归档岗
- 告警原文：用户反馈购物车打不开，接口 `/cart` 返回 500
- 归档时间：2026-09-27T01:54:00+08:00（+08:00，与全案材料一致）
- 结论定性：**外部干预（计划内演练）导致的服务中断**；非资源耗尽、非应用缺陷、非配置/发布变更、非系统自愈
- 数据来源：本工单 `01-dispatch.md` / `02-log.md` / `03-rca.md` / `04-action.md` 与 `ticket.json`（14 条 `evidence` + `action_plan.approval` + `action_plan.execution`）。本文不引入工单之外的信息。

> 证据引用约定：`[E1]`~`[E14]` 对应 `ticket.json` 中 `evidence` 数组的第 1~14 条（按原顺序编号）；流程类结论引用 `action_plan.approval` / `action_plan.execution`。

---

## 一、故障概述

**2026-09-27 01:41:06（+08:00），购物车数据存储容器 `sockshop-carts-db-1` 被显式优雅停止（SIGTERM，退出码 0）并脱离 `sockshop_default` 网络，导致其上游 `carts` 应用无法解析主机名 `carts-db`；`carts` 的 Mongo 驱动在 10s `serverSelectionTimeout` 耗尽后抛错，用户可见接口 `/cart` 因此返回 HTTP 500。**

- 影响范围：**P1，核心交易链路的购物车功能不可用**。观测面 `/cart` 100% 失败，单次耗时固定约 10.0s（等于驱动超时值，非应用变慢）[E3][E4][E9]。
- 受害方而非根因：`front-end` / `edge-router` 仅透传 500，`edge-router` 近 60 分钟无任何 cart 或 500 记录 [E6][E9]。
- 依赖链路：`用户 -> front-end/api-gateway -> carts -> carts-db`，故障点在链路末端的 `carts-db` [E7][E9][E10]。

---

## 二、时间线

按 `evidence[].at` 与证据原文中的事件时刻还原（全部 +08:00）。

| 时间（+08:00） | 事件 | 证据来源 |
| --- | --- | --- |
| 2026-09-25 16:40:22 | `carts-db` 启动 | [E7] `StartedAt=2026-09-25T08:40:22Z` |
| 2026-09-25 16:53:45 | `carts` 启动，此后连续运行 33h+ 未重启 | [E7] `carts` 容器 `StartedAt` / `RestartCount=0` |
| 2026-09-25 09:00 ~ 2026-09-26 17:40 | `carts` 零 ERROR，**故障前基线干净**，无渐进劣化 | [E13] |
| 2026-09-27 01:41:05 | 一次一次性 SSH 会话自 `112.32.139.19` 建立（密钥指纹与既有运维会话相同） | [E14] `/var/log/auth.log` |
| **2026-09-27 01:41:06.45** | `container kill signal=15` —— `carts-db` 收到 SIGTERM | [E5][E8] docker events |
| 2026-09-27 01:41:06.95 | `network disconnect sockshop_default` —— `carts-db` 脱网 | [E8][E10] |
| 2026-09-27 01:41:06.97 | dockerd 打印 `stopping restart-manager`，`restart: always` 被主动解除 | [E8] journalctl |
| 2026-09-27 01:41:06.98 | `container stop` + `container die (exitCode=0)` | [E5][E8] |
| 2026-09-27 01:41:07 | 上述 SSH 会话断开（存活约 2 秒） | [E14] |
| **2026-09-27 01:41:15** | `carts` 驱动 monitor 线程首次报 `MongoSocketException: carts-db`（停止后约 9s，合 10s 心跳周期） | [E2][E4] |
| 2026-09-27 01:43:21 | 首次 `No server chosen ... Waiting for 10000 ms` | [E3][E4] |
| **2026-09-27 01:43:31** | **首个用户请求级 ERROR（`/cart` 500）** | [E3][E4] |
| 2026-09-27 01:45:00 | 工单创建（`metrics.started_at`） | `ticket.json` |
| 2026-09-27 01:45:25 | 窗口内第二次 500（间歇，间隔约 114s） | [E4] |
| 2026-09-27 01:46:00 | 日志分析岗取证回传（E1~E6） | [E1]~[E6] |
| 2026-09-27 01:50:00 | 根因分析岗取证回传（E7~E14），故障仍在持续 | [E7]~[E14] |
| 2026-09-27 01:51:40 | 核心自然人审批通过（仅 A1） | `action_plan.approval` |
| 2026-09-27 01:53:10 | 恢复动作执行（容器 `StartedAt`） | `action_plan.execution` |
| 2026-09-27 01:54:00 | 只读验证完成，故障闭环 | `action_plan.execution.verification` |

因果链：**停止（01:41:06）→ 脱网 → 驱动报错（01:41:15）→ 首个 500（01:43:31）→ 持续**。停止动作早于首个 500 约 2.5 分钟，时序方向明确，可排除「停止是事后处置动作」[E3][E5][E8]。

---

## 三、根因

**根因服务：`carts-db`（在其上游 `carts` 上以 HTTP 500 透传）。** 采用根因岗结论：

1. `carts-db` 于 2026-09-27 01:41:06 被**显式优雅停止**：收到 `signal 15 (Terminated)`，走完 WiredTiger 正常关停流程后 `shutting down with code:0`；`ExitCode=0`、`OOMKilled=false`、`RestartCount=0` [E5][E7]。
2. 决定性证据：docker events 序列为 `kill(signal=15)` → `network disconnect` → `container stop` → `container die(exitCode=0)`，且 dockerd 打印 `stopping restart-manager`。Docker 仅在收到 **stop 请求** 时才发出 `container stop` 与 `stopping restart-manager`，进程自行崩溃只会出现 `die` [E8]。
3. 容器脱网后 `carts` 无法解析 `carts-db`（`getent hosts carts-db` 解析失败、容器无 IP），驱动在 `serverSelectionTimeout='10000 ms'` 耗尽后抛 `MongoTimeoutException` → `DataAccessResourceFailureException`，`/cart` 返回 500 [E2][E3][E9][E10]。

**假设验证（对应调度岗 A/B/C）**

| 假设 | 判定 | 关键证据 |
| --- | --- | --- |
| A：`carts-db` 故障导致级联 | **成立**（性质修正为「被显式优雅停止」，非崩溃/OOM/连接池耗尽） | [E5][E7][E8] |
| B：`carts` 应用自身异常 | **不成立** —— `carts` 自身 `/health` 报 `carts: OK`、`carts-db: err`；非 DB 路由 `/` 返回 200；异常为下游 DNS 解析失败而非业务抛错；`/cart` 固定约 10.0s 恰等于驱动超时值 | [E9][E6][E3] |
| C：近期配置/发布变更引入 | **不成立** —— compose 文件 mtime 距故障约 1.8 天且故障前无改动，git 工作区干净，镜像与 `config-hash` 未变 | [E14] |
| 是否单点资源耗尽 | **否** —— 主机内存故障后不降反升（692.3 → 712.8 MB，mongo 优雅退出释放内存），`dmesg` 无 OOM，mongo 全生命周期峰值并发连接仅 2 条 | [E11][E12][E5] |
| 是否系统自愈 | **否** —— exit 0 / 出现 `container stop` 事件 / `RestartCount=0` / `restart-manager` 被主动解除，四项全与自愈相反 | [E5][E7][E8] |

**故障性质**：外部主动的停止动作，结合 `action_plan.approval.note`（「本故障为**计划内演练**（S0 背景确认结论已知）」），定性为**计划内演练中的服务中断**，而非系统故障。停止动作的具体发起者身份仍属未证实项（见 §七）。

---

## 四、证据链

`ticket.json` 中 14 条 `evidence` 逐条列出（编号即数组下标 + 1）。

| 编号 | 来源岗位 | 数据源（`evidence.source`） | 关键内容（`summary`） |
| --- | --- | --- | --- |
| E1 | 日志分析岗 | `ssh ... 'date; docker ps -a ...'` | `carts-db` 已退出（Exited 0，约 3 分钟前）；`carts` 未重启（Up 33h），故障面在下游 DB 非运行态 |
| E2 | 日志分析岗 | `docker logs --timestamps --since 45m sockshop-carts-1` | `carts` 驱动 monitor 自 17:41:15Z 起持续抛 `MongoSocketException` / `UnknownHostException: carts-db`（域名解析失败，非 connection refused） |
| E3 | 日志分析岗 | `docker logs ... \| grep -E 'ERROR\|No server chosen\|Caused by'` | 首个 500 于 01:43:31；异常为 `DataAccessResourceFailureException` 包装 `MongoTimeoutException`（等待 `carts-db:27017` 超时 10s），根 cause 为 `UnknownHostException` |
| E4 | 日志分析岗 | 首现时间 / 速率统计 / 关键字排除 | 首次连接异常 01:41:15；500 共 2 次（01:43:31、01:45:25）间歇；`connection refused`/`too many connections`/`OOM`/`deadlock` 命中均为 0 |
| E5 | 日志分析岗 | `docker logs --since 3h sockshop-carts-db-1; docker inspect ...` | `carts-db` 于 01:41:06 收 `signal 15`，正常走完 WiredTiger 关停后 code:0；`ExitCode=0 OOMKilled=false RestartCount=0 Status=exited` 且未被拉起；关键错误关键字全 0 |
| E6 | 日志分析岗 | `docker logs --since 60m sockshop-edge-router-1 \| grep -i cart` | 上游 `edge-router` 近 60 分钟无 cart 字样与 500，无独立错误证据；`carts` 未打印访问日志，500 与 `/cart` 的对应依据告警原文与唯一异常栈推定 |
| E7 | 根因分析岗 | `docker inspect sockshop-carts-db-1 / sockshop-carts-1` | `carts-db` 退出码 0、非 OOM → 优雅退出；`RestartPolicy=always` 却未被拉起 → 收到显式 stop；`carts` 自 09-25 16:53 持续运行未重启 |
| E8 | 根因分析岗 | `docker events --since 60m; sudo journalctl -u docker` | **决定性证据**：含 `container stop` 与 dockerd `stopping restart-manager`，仅收到 stop 请求时才产生；`signal=15`（非 9）给出优雅退出窗口；`network disconnect` 解释随后 DNS 失败 |
| E9 | 根因分析岗 | `curl http://172.19.0.2/health`（直连 `carts`，绕开网关） | 分离假设 A/B 的决定性一条：`carts=OK`、`carts-db=err`；`/` 返回 200，`/carts/1` 返回 500 耗时 10.045s。根因在 `carts-db` |
| E10 | 根因分析岗 | `docker network inspect sockshop_default; docker inspect -f IP; getent hosts carts-db` | `carts-db` 已脱离网络且无 IP（`invalid IP`），集群 DNS 解析失败（`exit=2`），与 `UnknownHostException` 自洽，故障传播闭环 |
| E11 | 根因分析岗 | Prometheus `/api/v1/targets`、指标名、node 指标 | **数据源盲区确认**：仅抓 node-exporter 与自身，无 `container_*`/`cadvisor_*` 及应用指标；主机内存故障后不降反升、负载/磁盘/inode 正常 |
| E12 | 根因分析岗 | `sudo dmesg -T \| grep -iE 'oom\|killed process\|out of memory'` | 无输出，内核无 OOM Killer 记录，与 `OOMKilled=false` 互证 |
| E13 | 根因分析岗 | `docker logs sockshop-carts-1 \| grep ERROR \| 按日期小时聚合` | 故障前基线干净（09-25 09:00~09-26 17:40 零 ERROR），错误从 0 突增；09-25 08 时段的 26 条同类 ERROR 为更早一次不同源事件 |
| E14 | 根因分析岗 | `ls -la docker-compose.yml; git log/status; last; auth.log; bash_history` | 假设 C 否定：compose 与 git 故障前无变更；停止动作的时间相关性由 01:41:05~01:41:07 一次性 SSH 会话体现（相关性证据，非书证）；`bash_history` 未 flush |

---

## 五、处置动作与实际结果

### 5.1 审批情况

| 项 | 内容 | 出处 |
| --- | --- | --- |
| 是否经人工审批 | **是** | `action_plan.approval` |
| 审批人 | **核心自然人（用户）** | `action_plan.approval.by` |
| 审批时间 | **2026-09-27T01:51:40+08:00** | `action_plan.approval.at` |
| 批准范围 | **仅 A1：恢复 `carts-db`（对应 S1，命令 `docker start sockshop-carts-db-1`）** | `action_plan.approval.approved_scope` |
| 未批准范围 | A2（条件性重启 `carts`）、A3（接入 cAdvisor + 补告警规则）、A4（未授权操作核查）均**不在本次批准范围** | `action_plan.approval.excluded` |

审批依据：根因岗按只读立场仅给建议、处置岗无执行能力且方案明确「A2 不预先批准、A3 可独立推进、A4 仅在 S0 判定为非计划内时启动」；`action_plan.approval.note` 同时载明本故障为计划内演练，且按设计破坏性操作由核心自然人手工执行。

### 5.2 执行情况

| 项 | 内容 |
| --- | --- |
| 执行人 | **核心自然人（用户）手工执行**；AI 全程无执行能力（§5.5） |
| 执行动作 | A1 / S1：`docker start sockshop-carts-db-1` |
| 执行时刻 | **2026-09-27T01:53:10+08:00**，取自容器 `StartedAt`（`docker inspect`），非人工打点 |
| 回滚 | **未触发**（A1 的既定回滚为 `docker stop sockshop-carts-db-1`，全程未读写/删除数据卷） |

### 5.3 验证结果（主编排会话只读验证）

| 步骤 | 预期 | 实测 | 判定 |
| --- | --- | --- | --- |
| S2 容器与入网 | `Up` 且重入 `sockshop_default` | `State=running`，已重入网络，`RestartCount=0` | 通过 |
| S3 `carts` 侧依赖健康度 | `carts-db` 由 `err` 转 `OK` | `/health` 返回 `carts=OK` 且 `carts-db=OK` | 通过 |
| S4 用户态 `/cart` | 200 且耗时回亚秒级 | `/cart` 返回 **200、耗时 22ms**（故障期间为 500、10.0s） | 通过 |

说明：S3/S4 通过即证明「驱动 SINGLE 模式自动重连」生效，**未触发 S5（无需重启 `carts`）**，与根因岗「预计无需重启 carts」的判断一致 [E9 相关结论 / 03-rca §八.1]。

### 5.4 残留异常

`/orders` 仍返回 500（44ms），**判定与本次故障无关、未归因，单列待查**：修复前后一致；耗时形态（8ms/0.4ms/44ms）与 `/cart` 的 10s 超时明显不同；`orders` 与 `orders-db` 均 `Up 2 days` 且近期无日志。该现象在 `03-rca.md` §七.5 已如实标注为「不能认定由其引起，也不能认定既有」。（出处：`action_plan.execution.remaining_anomaly`）

### 5.5 执行能力边界

AI（含处置岗、主编排会话）**无任何执行能力**，不代批、不跳过审批、不提前执行；启停类动作受 `block_destructive.py` 护栏约束，须经人工审批后由有执行权限者实施（出处：`04-action.md` §七、`action_plan.notes`）。

---

## 六、改进建议

以下建议均可落地，且均指向本工单已暴露的具体缺口。

### F1 补齐监控盲区与告警规则（治本优先级最高，需人工审批）

1. **接入 cAdvisor** 提供容器级指标（`container_*`）。当前 Prometheus 只抓 node-exporter 与自身，`carts-db` 停止**没有任何指标能发现** [E11]。
2. **暴露 `carts` 应用指标**：`carts` 为 Spring Boot，actuator 已存在，但 `/actuator/health` 当前返回 404，需确认暴露配置并以 micrometer 输出 `/cart` 的成功率与延迟直方图。
3. **补充 Prometheus 告警规则**两条最小集：①容器运行状态异常（如 `up{job=~"carts.*"}==0` 或容器 `running` 为 0 持续 30s）；②关键路径 `/cart` 5xx 率超阈值。本次故障链路上**没有任何一条规则会触发**，用户反馈是唯一发现渠道 [E11][E13]。
4. **验收标准**：人工 `docker stop sockshop-carts-db-1` 后，告警应在秒级触发，且「上游应用异常」与「下游依赖不可达」可在指标层直接区分，不再依赖事后翻日志。

### F2 把「服务被停止」纳入巡检与演练后置校验（需人工审批）

`restart: always` 在收到显式 `stop` 请求时会被 dockerd 主动解除（`stopping restart-manager`）[E8]，即**任何 stop 类操作都会静默使自动重启失效**。建议：①演练脚本对每个 `docker stop` 配对一条后置 `docker start` + 健康校验；②增加低频巡检，检查 compose 声明了 `restart: always` 的容器是否处于 `exited` 且 `RestartCount=0` 的矛盾态。

### F3 `/orders` 500 单列排查（建议立项）

`/orders` 500 与本次故障不同源、无法归因于 `carts-db`，若不单独跟踪会被 `/cart` 的修复动作掩盖形成漏判。建议另立工单，以 `orders -> orders-db` 链路为范围单独取证。（出处：`03-rca.md` §七.5、`action_plan.steps[S6]` 第 3 项）

### F4 未授权操作核查（条件启动）

本工单经 S0 判定为**计划内演练**，故 A4/F2 核查**未启动**。若后续出现同类停止动作而无演练记录，应按 `action_plan.followups[F2]` 核查操作来源与授权。

### F5 预案化识别口径

将本次故障模式固化进值班手册：`carts` 日志出现 `UnknownHostException: carts-db` + `/cart` 固定 10s 超时 ⇒ **先查 `carts-db` 容器是否被停**，而不是查应用代码或扩容。注意该症状在本环境已出现两次但**不同源**（09-25 08 时段为 DB 尚未就绪的时序问题，本次为运行中被停止），不应合并为一类 [E13][E14]。

---

## 七、本次未覆盖 / 待查（如实标注）

1. **无 cAdvisor / 容器级指标：本次未覆盖。** Prometheus 只抓 node-exporter 与自身，不存在 `container_*` / `cadvisor_*` [E11]。
2. **无应用指标（`carts` 成功率与延迟历史曲线）：本次未覆盖。** 无 `tomcat` / `http` / `jvm` / `mongo_exporter` 类指标名，该数据源无数据 [E11]。已用实时 curl + 访问日志替代，但替代不了历史曲线。
3. **`carts-db` 容器 CPU/内存/连接数历史曲线：本次未覆盖。** 同上，无容器级指标源；连接数仅能用 mongo 自身日志间接推断 [E11][E5]。
4. **Drain 日志模板解析：本次未覆盖。** 本工单材料中无任何 Drain 相关取证记录，日志侧结论均由 `grep` + 人工归纳得出。
5. **停止动作的发起者与意图：未证实（待查）。** 仅有相关性证据（01:41:05~01:41:07 一次性 SSH 会话恰夹住停止事件）；Docker 不记录 API 调用方、`sudo` 审计无对应 `docker stop` 记录、`bash_history` 未 flush 故不含该命令 [E14]。
6. **`carts-db` 数据完好性：未证实。** 未做挂载读取操作；仅由 WiredTiger 正常 shutdown 推测损坏风险低 [E5]。
7. **`/orders` 500：未归因，待单独排查**（见 §5.4）。
8. **调度岗 P0 升级判据：证据不足以判定。** `/orders` 形态不同、`/login` 401 属未带凭证的正常响应、`/catalogue` 200 正常，故未升级 P0 [E11 相关 / 03-rca §七.5]。

---

## 八、耗时口径（重要）

| 指标 | 值 | 说明 |
| --- | --- | --- |
| `metrics.started_at` | 2026-09-27T01:45:00+08:00 | 工单创建 |
| `metrics.ended_at` | 2026-09-27T01:54:00+08:00 | 只读验证完成 |
| 总墙钟时长 | 540 s | 01:45:00 → 01:54:00 |
| **人工审批等待** | **160 s（2.7 min）** | 01:49:00 → 01:51:40，**单独记录、不计入机器耗时** |
| **`metrics.elapsed_s`（机器耗时）** | **380 s** | 540 − 160；即 01:45:00→01:49:00（240s）+ 01:51:40→01:54:00（140s） |

口径理由：人工审批是 OPC 设计的一部分，将其计入会**系统性拉长本运行时的耗时指标、使对照失真**，故按要求将「机器耗时」与「人工审批耗时」分开记录，`elapsed_s` 仅取机器耗时。

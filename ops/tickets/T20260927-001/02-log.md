# T20260927-001 日志分析岗取证记录

- 工单号：T20260927-001
- 岗位：日志分析岗
- 取证时间：2026-09-27T01:46:00+08:00（远端基准 `date` = 2026-09-27T01:45:00+0800）
- 数据窗口：告警前 15 分钟至今，即 UTC 17:30–17:45（北京 01:30–01:45）
- 时区说明：**容器日志时间戳为 UTC，北京时间为 UTC+8**，下文同时标注
- 只读取证，未执行任何启停类命令

## 命令与原始输出

### 1. 远端时间基准 + 全容器状态

命令：
```
ssh -F ops/ssh_config ubuntu@101.34.27.38 'date "+%Y-%m-%dT%H:%M:%S%z"; docker ps -a --format "{{.Names}}\t{{.Status}}"'
```

原始输出（节选关键行）：
```
2026-09-27T01:45:00+0800
sockshop-carts-db-1     Exited (0) 3 minutes ago
sockshop-carts-1        Up 33 hours
sockshop-front-end-1    Up 2 days
sockshop-edge-router-1  Up 2 days
...（其余 14 个容器均 Up 2 days）
```

归纳：`carts-db` 容器**已退出**（Exited 0，约 3 分钟前）；`carts` 容器**未重启**（Up 33 hours），故障非 carts 进程崩溃，而是其下游 DB 处于非运行态。

### 2. carts 容器日志（近 45–60 分钟，带时间戳）

命令：
```
ssh -F ops/ssh_config ubuntu@101.34.27.38 'docker logs --timestamps --since 45m sockshop-carts-1 2>&1 | tail -n 120'
```

原始输出（关键片段）：
```
2026-09-26T17:43:46.592939379Z 2026-09-26 17:43:46.592  INFO [carts,,,] 7 --- [-carts-db:27017] org.mongodb.driver.cluster : Exception in monitor thread while connecting to server carts-db:27017
2026-09-26T17:43:46.592996871Z com.mongodb.MongoSocketException: carts-db: Try again
2026-09-26T17:43:46.593042706Z Caused by: java.net.UnknownHostException: carts-db: Try again
...
2026-09-26T17:44:26.603727741Z com.mongodb.MongoSocketException: carts-db: Try again
2026-09-26T17:44:26.603757547Z Caused by: java.net.UnknownHostException: carts-db: Try again
```

归纳：`carts` 的 Mongo 驱动后台 monitor 线程自 UTC 17:41:15 起持续抛 `MongoSocketException: carts-db` / `java.net.UnknownHostException: carts-db`（**域名解析失败**），并非 `connection refused`。

### 3. carts 容器中 500 对应的 stack trace

命令：
```
ssh -F ops/ssh_config ubuntu@101.34.27.38 'docker logs --timestamps --since 60m sockshop-carts-1 2>&1 | grep -n -E "ERROR|Exception:|Caused by|GET /cart|HTTP 500|500 " | head -n 60'
ssh -F ops/ssh_config ubuntu@101.34.27.38 'docker logs --timestamps --since 60m sockshop-carts-1 2>&1 | grep -m 5 -E "ERROR|Exception in thread|Servlet.service|Status 500"'
```

原始输出（关键片段）：
```
2026-09-26T17:43:21.580509501Z 2026-09-26 17:43:21.580 INFO [carts,4cd7d6231c4951d5,5750abcc50f84adf,false] 7 --- [p-nio-80-exec-4] org.mongodb.driver.cluster : No server chosen by ReadPreferenceServerSelector{readPreference=primary} ... all=[ServerDescription{address=carts-db:27017, type=UNKNOWN, state=CONNECTING, exception={com.mongodb.MongoSocketException: carts-db: Try again}, caused by {java.net.UnknownHostException: carts-db: Try again}}]. Waiting for 10000 ms before timing out

2026-09-26T17:43:31.733394729Z 2026-09-26 17:43:31.726 ERROR [carts,,,] 7 --- [p-nio-80-exec-4] o.a.c.c.C.[.[.[/].[dispatcherServlet] : Servlet.service() for servlet [dispatcherServlet] in context with path [] threw exception [Request processing failed; nested exception is org.springframework.dao.DataAccessResourceFailureException: Timed out after 10000 ms while waiting for a server that matches ReadPreferenceServerSelector{readPreference=primary}. Client view of cluster state is {type=UNKNOWN, servers=[{address=carts-db:27017, type=UNKNOWN, state=CONNECTING, exception={com.mongodb.MongoSocketException: carts-db}, caused by {java.net.UnknownHostException: carts-db}}]; nested exception is com.mongodb.MongoTimeoutException: Timed out after 10000 ms ...] with root cause

2026-09-26T17:43:31.733427677Z com.mongodb.MongoTimeoutException: Timed out after 10000 ms while waiting for a server that matches ReadPreferenceServerSelector{readPreference=primary}. ...
```

归纳：500 由 **Mongo 驱动层超时** 抛出 —— `org.springframework.dao.DataAccessResourceFailureException` / `com.mongodb.MongoTimeoutException: Timed out after 10000 ms`，触发点是 `carts-db:27017` 处于 `UNKNOWN/CONNECTING`，根 cause 为 `java.net.UnknownHostException: carts-db`。属**下游 DB 调用失败**类，非业务代码自身抛出。栈顶为 Tomcat/Tomcat-Embed 8.5.11 + Spring MVC，请求线程 `p-nio-80-exec-4`。

### 4. 首现时间 / 速率趋势 / 关键字排除（carts）

命令：
```
ssh ... 'docker logs --timestamps --since 24h sockshop-carts-1 2>&1 | grep -m 1 "MongoSocketException"'
ssh ... 'docker logs --timestamps --since 24h sockshop-carts-1 2>&1 | grep -m 1 "No server chosen"'
ssh ... 'docker logs --timestamps --since 60m sockshop-carts-1 2>&1 | grep -E "MongoSocketException: carts-db$|MongoSocketException: carts-db: Try again|ERROR" | cut -c1-16 | sort | uniq -c'
ssh ... 'docker logs --since 60m sockshop-carts-1 2>&1 | grep -c "Servlet.service() for servlet"'
ssh ... 'for k in "Connection refused" "too many connections" "OutOfMemory" "deadlock"; do ... grep -c "$k"; done'
```

原始输出：
```
=== carts 首次 MongoSocketException (24h 内) ===
2026-09-26T17:41:15.392471762Z com.mongodb.MongoSocketException: carts-db: Try again
=== carts 首次 No server chosen ===
2026-09-26T17:43:21.580509501Z ... No server chosen ... Waiting for 10000 ms before timing out
=== 每分钟错误/异常计数 (近60m) ===
      3 2026-09-26T17:41
      2 2026-09-26T17:42
      8 2026-09-26T17:43
      2 2026-09-26T17:44
=== Servlet.service 500 次数 ===
2
=== 关键字命中 ===
Connection refused     : 0
too many connections   : 0
OutOfMemory            : 0
deadlock               : 0
```

前两条 500 ERROR 时间（带时间戳 grep）：
```
2026-09-26T17:43:31.733394729Z  17:43:31.726 ERROR
2026-09-26T17:45:25.118288269Z  17:45:25.117 ERROR
```

归纳：
- **首次异常**：UTC 17:41:15（北京 01:41:15）出现首条 `MongoSocketException: carts-db`。
- **500 首次**：UTC 17:43:31（北京 01:43:31），因驱动需等待 10s 超时后才抛错，比连接失败晚约 2 分 16 秒。
- **持续性**：持续未恢复。请求态 500 分别出现在 01:43:31 与 01:45:25，后台 monitor 异常持续到 17:45:15 之后仍在刷新，取证时仍未停止。
- **速率趋势**：monitor 异常行按分钟计 17:41=3、17:42=2、17:43=8、17:44=2，量级平稳、无陡增；用户态 500 为**间歇性**（间隔约 114 秒），与请求到达相关，每次前置 10s 超时。
- **关键字排除**：窗口内 `connection refused` / `too many connections` / `OutOfMemory` / `deadlock` 命中均为 0。

### 5. carts-db 容器日志与退出状态

命令：
```
ssh ... 'docker logs --timestamps --since 45m sockshop-carts-db-1 2>&1 | tail -n 120'
ssh ... 'docker logs --timestamps --since 3h sockshop-carts-db-1 2>&1 | tail -n 40'
ssh ... 'docker inspect sockshop-carts-db-1 --format "ExitCode=... OOMKilled=... RestartCount=... StartedAt=... FinishedAt=... Status=..."'
ssh ... 'for k in "too many connections" "max_connections" "Connection refused" "FATAL" "slow query"; do ... grep -ci "$k"; done'
```

原始输出：
```
2026-09-26T17:41:06.465586814Z 2026-09-26T17:41:06.453+0000 I CONTROL  [signalProcessingThread] got signal 15 (Terminated), will terminate after current cmd ends
2026-09-26T17:41:06.472468288Z ... NETWORK  [signalProcessingThread] shutdown: going to close listening sockets...
2026-09-26T17:41:06.473418540Z ... NETWORK  [signalProcessingThread] closing listening socket: 7
2026-09-26T17:41:06.474780210Z ... NETWORK  [signalProcessingThread] removing socket file: /tmp/mongodb-27017.sock
2026-09-26T17:41:06.481410553Z ... FTDC     [signalProcessingThread] Shutting down full-time diagnostic data capture
2026-09-26T17:41:06.492103484Z ... STORAGE  [signalProcessingThread] WiredTigerKVEngine shutting down
2026-09-26T17:41:06.637412408Z ... STORAGE  [signalProcessingThread] shutdown: removing fs lock...
2026-09-26T17:41:06.639665895Z ... CONTROL  [signalProcessingThread] shutting down with code:0

ExitCode=0 OOMKilled=false RestartCount=0 StartedAt=2026-09-25T08:40:22.256286829Z FinishedAt=2026-09-26T17:41:06.655677077Z Status=exited

=== carts-db 关键关键字 ===
too many connections     : 0
Connection refused       : 0
max_connections          : 0
FATAL                    : 0
slow query               : 0
```

归纳：`carts-db` 于 **UTC 17:41:06（北京 01:41:06）收到 signal 15 (SIGTERM)**，走完 WiredTiger 正常关停流程后 `shutting down with code:0`；`ExitCode=0`、`OOMKilled=false`、`RestartCount=0`、`Status=exited`。其运行区间为 2026-09-25T08:40:22Z 至 2026-09-26T17:41:06Z，之后**未被拉起**。全日志内 `too many connections` / `max_connections` / `Connection refused` / `FATAL` / `slow query` 命中均为 0。关停前最近的日志为正常的 `connection accepted` 记录，无报错前兆。

### 6. 上游 edge-router 交叉核对（辅助）

命令：
```
ssh ... 'docker logs --timestamps --since 60m sockshop-edge-router-1 2>&1 | grep -iE "cart" | tail -n 15'
ssh ... 'docker logs --since 60m sockshop-edge-router-1 2>&1 | grep -c " 500 "'
```

原始输出：无匹配（cart 相关 0 行，500 计数 0）。

归纳：edge-router 近 60 分钟未记录到 cart 字样或 500，上游无独立错误证据，符合"下游故障经 carts 转成 500"的表现。`carts` 日志本身亦无 `GET /cart` 字面量（该服务未打印访问日志，仅有异常栈），故 500 与 `/cart` 的对应关系依据告警原文与唯一异常栈推定。

## 事实汇总（只报事实，不下根因结论）

| 项 | 事实 |
| --- | --- |
| carts-db 首次关停 | 北京 01:41:06（UTC 17:41:06），signal 15 (SIGTERM)，exit code 0，非 OOM |
| carts-db 当前状态 | Exited (0)，RestartCount=0，未自动拉起 |
| carts 首次异常 | 北京 01:41:15，`MongoSocketException` / `UnknownHostException: carts-db` |
| carts 首次 500 | 北京 01:43:31，`MongoTimeoutException: Timed out after 10000 ms` → `DataAccessResourceFailureException` |
| carts 500 次数/趋势 | 窗口内 2 次（01:43:31、01:45:25），间歇，间隔约 114s，均前置 10s 超时 |
| carts 异常持续时间 | 01:41:15 起持续，取证时（01:45:15+）未停止 |
| 错误性质 | 下游 `carts-db:27017` 不可达（DOMAIN 解析失败），非 `connection refused` |
| 关键字排除 | `too many connections` / `OOM` / `deadlock` / `max_connections` / `slow query` / `FATAL` 均为 0 |
| carts 进程 | Up 33 hours，未重启，非应用进程崩溃 |
| 时间相关性 | carts-db SIGTERM(01:41:06) → carts 首个连接异常(01:41:15, +9s) → 首个 500(01:43:31, +2m25s) |

## 待根因岗验证的疑点（本岗不结论）

1. `carts-db` 为何在 01:41:06 收到 SIGTERM（人为操作 / 编排器 / 资源回收 / 健康检查），须查编排或操作记录。
2. `carts` 报的是 `UnknownHostException`（域名解析失败）而非 `connection refused`，容器仍 Exited 状态下 Docker DNS 对已停止容器名的解析行为需确认。
3. `carts-db` 是否配置 restart policy，为何退出后未自动恢复。

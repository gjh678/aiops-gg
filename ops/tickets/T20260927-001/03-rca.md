# T20260927-001 根因分析报告

- 工单号：T20260927-001
- 岗位：根因分析岗
- 报告时间：2026-09-27T01:50:00+08:00
- 告警原文：用户反馈购物车打不开，接口 `/cart` 返回 500
- 依赖链路：用户 -> front-end/api-gateway -> carts -> carts-db
- 取证方式：只读（docker inspect / logs / events、文件与日志读取、curl 探测、Prometheus 查询）。未执行任何启停、修改、重启类操作。

> 时区约定：全文时间统一为 **+08:00（服务器本地时间）**。容器内应用与 MongoDB 日志为 UTC，
> 换算关系：UTC + 8h = 本地。例：mongo `2026-09-26T17:41:06+0000` = 本地 `2026-09-27 01:41:06`。

---

## 一、结论摘要

**根因服务定位：`carts-db`（在其上游 `carts` 上以 500 形式透传）。**

`carts-db` 容器于 **2026-09-27 01:41:06** 被**显式停止**（graceful，SIGTERM/signal 15，退出码 0），
容器随后脱离 `sockshop_default` 网络，导致 `carts` 应用无法解析主机名 `carts-db`，
MongoDB 驱动在 10s `serverSelectionTimeout` 后抛错，最终 `/cart` 返回 HTTP 500。

**关键排除项**：本次故障**不是**资源耗尽类故障，**不是**应用自身缺陷，**不是**配置/发布变更引入。

| 项 | 判定 | 置信度 |
| --- | --- | --- |
| 假设 A：`carts-db` 故障导致级联 | **是**（但性质是「被显式停止」，非崩溃/OOM/连接池耗尽） | 高（0.95） |
| 假设 B：`carts` 应用自身异常 | **否** | 高（0.95） |
| 假设 C：近期变更（配置/发布）引入 | **否**（无配置/发布变更；但存在「人为操作变更」，即根因动作本身） | 高（0.90） |
| 根因服务 = `carts-db` | **是** | 高（0.95） |
| 是否为单点资源耗尽 | **否** | 高（0.90） |
| 是否系统自愈 | **否**，为外部主动停止（大概率故障注入） | 中高（0.80） |

---

## 二、执行的命令与输出

### 2.1 容器存活状态

```
$ ssh -F ops/ssh_config ubuntu@101.34.27.38 "docker ps -a --format '{{.Names}}\t{{.Status}}\t{{.Image}}'"
```

摘录（全部 17 个容器中唯一异常项）：

```
sockshop-carts-db-1      Exited (0) 3 minutes ago        mongo:3.4
sockshop-carts-1         Up 33 hours                     weaveworksdemos/carts:0.4.8
sockshop-user-sim-1      Exited (0) 34 hours ago         weaveworksdemos/load-test:0.1.1   <- 压测任务正常跑完，非故障
（其余 orders/catalogue/user/payment/shipping/rabbitmq/front-end/edge-router 等均 Up 2 days）
```

**观察**：`carts-db` 已退出且**未在重启**（其 restart policy 为 `always`，异常）；`carts` 自身仍在运行。

### 2.2 容器状态细节（inspect）

```
$ docker inspect sockshop-carts-db-1 --format '...'
Name=/sockshop-carts-db-1
State=exited
ExitCode=0
OOMKilled=false
RestartCount=0
StartedAt=2026-09-25T08:40:22Z   (= 本地 2026-09-25 16:40:22)
FinishedAt=2026-09-26T17:41:06Z  (= 本地 2026-09-27 01:41:06)
Error=
RestartPolicy=always
```

```
$ docker inspect sockshop-carts-1 --format '...'
State=running  ExitCode=0  OOMKilled=false  RestartCount=0
StartedAt=2026-09-25T08:53:45Z   RestartPolicy=always
```

**观察**：
- `ExitCode=0` + `OOMKilled=false` → 非崩溃、非 OOM，属**优雅退出**。
- `RestartPolicy=always` 却**未重启** → 说明收到了**显式的 stop 请求**（详见 2.4、2.5）。
- `carts` 自 2026-09-25 08:53:45Z 起持续运行、未重启 → 排除「carts 反复崩溃」。

### 2.3 现场症状复现（服务端 :80 入口）

```
$ for p in / /cart /carts /carts/1 /orders /login /catalogue /user/1; do
    curl -s -o /dev/null -w "HTTP %{http_code} t=%{time_total}s\n" --max-time 15 "http://localhost$p"; done

/                HTTP 200  t=0.002s
/cart            HTTP 500  t=10.062s     <-- 告警症状，注意 ~10s 停顿
/carts           HTTP 404  t=0.045s
/carts/1         HTTP 404  t=0.045s
/orders          HTTP 500  t=0.045s      <-- 见 §七 未能证实项 6
/login           HTTP 401  t=0.034s      (未带凭证，401 属正常)
/catalogue       HTTP 200  t=0.005s
/user/1          HTTP 404  t=0.045s
```

**观察**：`/cart` 是 500 且**固定耗时约 10 秒**；站点首页与 `/catalogue` 200 正常；
`/carts`、`/carts/1`、`/user/1` 的 404 为 Sock Shop 无该资源的正常响应。

### 2.4 `carts-db`（mongo）日志尾部

```
$ docker logs sockshop-carts-db-1 --tail 40
2026-09-25T08:40:23.517+0000 I NETWORK  [thread1] waiting for connections on port 27017
2026-09-25T08:40:33.105+0000 I NETWORK  [thread1] connection accepted from 172.19.0.2:44640 #1 (1 connection now open)
2026-09-25T08:41:14.606+0000 I NETWORK  [thread1] connection accepted from 172.19.0.2:36874 #2 (2 connections now open)
...（此后至停机前无任何新日志、无任何 WARNING/ERROR）
2026-09-26T17:41:06.453+0000 I CONTROL  [signalProcessingThread] got signal 15 (Terminated), will terminate after current cmd ends
2026-09-26T17:41:06.472+0000 I NETWORK  [signalProcessingThread] shutdown: going to close listening sockets...
2026-09-26T17:41:06.474+0000 I NETWORK  [signalProcessingThread] removing socket file: /tmp/mongodb-27017.sock
2026-09-26T17:41:06.492+0000 I STORAGE  [signalProcessingThread] WiredTigerKVEngine shutting down
2026-09-26T17:41:06.639+0000 I CONTROL  [signalProcessingThread] shutting down with code:0
```

统计：

```
$ docker logs sockshop-carts-db-1 2>&1 | grep -icE 'too many connections|max_connections|Error|Fatal|exception'
0                       <-- 无连接数超限、无错误
$ docker logs sockshop-carts-db-1 2>&1 | grep -c 'connection accepted'
10                      <-- 2 天累计仅 10 次连接建立，峰值并发 2 条
```

**观察**：
- 收到 **signal 15 (Terminated)** → 由外部 term 触发，非自身崩溃。
- `shutting down with code:0` → 优雅停机。
- **完全不存在** `too many connections` / `max_connections` / 慢查询 / 磁盘或内存报错 →
  **否定「连接池耗尽」**（该 DB 生命周期内峰值并发连接仅 2 条，远低于 64k 上限）。

### 2.5 Docker 事件与 daemon 日志（决定性证据）

```
$ docker events --since 60m --until 0s
2026-09-27T01:41:06.452+08:00 container kill  <332c84b8...> (name=sockshop-carts-db-1, signal=15)
2026-09-27T01:41:06.950+08:00 network disconnect 304c776c... (name=sockshop_default, type=bridge)
2026-09-27T01:41:06.976+08:00 volume unmount d714a243...
2026-09-27T01:41:06.976+08:00 volume unmount 2628bf1c...
2026-09-27T01:41:06.976+08:00 container stop  <332c84b8...> (name=sockshop-carts-db-1)
2026-09-27T01:41:06.982+08:00 container die  <332c84b8...> (exitCode=0, execDuration=118844, name=sockshop-carts-db-1)
```

```
$ sudo journalctl -u docker --since '2026-09-27 01:38' --until '2026-09-27 01:44'
01:41:06 dockerd[1037]: msg="stopping restart-manager" container=332c84b87d61...
01:41:06 dockerd[1037]: msg="received task-delete event from containerd" container=332c84b87d61...
```

**观察（这是全案最关键的一组证据）**：
1. 事件序列为 `kill(signal=15)` → `network disconnect` → `container stop` → `container die(exitCode=0)`。
   Docker 仅在收到 **stop 请求**（`POST /containers/{id}/stop`）时才发出 `container stop` 事件；
   若是进程自行崩溃，只会出现 `die`（异常退出码）而**不会有** `stop` 与 `stopping restart-manager`。
2. `kill` 携带 `signal=15` 而非 `signal=9` → 给了优雅退出的机会窗口（与 mongo 日志的 signal 15 吻合）。
3. dockerd 打印 `stopping restart-manager` → Docker **主动拆除该容器的重启管理器**，
   这正是 `restart: always` 未生效、容器退出后未被拉起的原因。
   **这是「有人显式停止它」与「它自己崩了」之间的分水岭。**
4. `network disconnect sockshop_default` → 容器脱离网络，直接解释了后续的 DNS 解析失败（见 2.7）。

### 2.6 `carts` 应用日志

```
$ docker logs sockshop-carts-1 --tail 60
...
2026-09-26 17:45:26.620  INFO [carts,,,] 7 --- [-carts-db:27017] org.mongodb.driver.cluster
  : Exception in monitor thread while connecting to server carts-db:27017

com.mongodb.MongoSocketException: carts-db: Try again
	at com.mongodb.ServerAddress.getSocketAddress(ServerAddress.java:188) ~[mongodb-driver-core-3.2.2.jar!/:na]
	...
Caused by: java.net.UnknownHostException: carts-db: Try again
	at java.net.InetAddress.getAllByName0(InetAddress.java:1276) ~[na:1.8.0_111-internal]
```

关键错误行（原始，含 10s 超时说明）：

```
2026-09-25 08:17:04.622 ERROR [...] o.a.c.c.C.[.[.[/].[dispatcherServlet]
  : Servlet.service() for servlet [dispatcherServlet] in context with path [] threw exception
  [Request processing failed; nested exception is org.springframework.dao.DataAccessResourceFailureException:
   carts-db; nested exception is com.mongodb.MongoSocketException: carts-db] with root cause
java.net.UnknownHostException: carts-db

2026-09-26 17:43:31.726 ERROR [...] : ... Timed out after 10000 ms while waiting for a server that
  matches ReadPreferenceServerSelector{readPreference=primary}.
  Client view of cluster state is {type=UNKNOWN, servers=[{address=carts-db:27017, type=UNKNOWN,
  state=CONNECTING, exception={com.mongodb.MongoSocketException: carts-db}, caused by
  {java.net.UnknownHostException: carts-db}}]
```

驱动启动期配置（同文件内一行 INFO，交代了 10s 的来源）：

```
INFO org.mongodb.driver.cluster : Cluster created with settings {hosts=[carts-db:27017],
  mode=SINGLE, requiredClusterType=UNKNOWN, serverSelectionTimeout='10000 ms', maxWaitQueueSize=500}
```

**观察**：
- 异常类型是 `MongoSocketException` → `java.net.UnknownHostException: carts-db`，
  即 **DNS 解析失败**，不是 `Connection refused`、不是超时读、不是应用业务异常。
  这与 §2.5 的 `network disconnect` 完全自洽：容器已不在网络上，所以主机名根本没得解析。
- `/cart` 的 10s 耗时 = 驱动 `serverSelectionTimeout='10000 ms'` 被耗尽，不是应用死循环。
- `maxWaitQueueSize=500` 从未被打满（DB 侧峰值并发仅 2）。

### 2.7 网络与 DNS 交叉验证

```
$ docker network inspect sockshop_default
sockshop-carts-1  172.19.0.2/16
（...carts-db 不在列表中...）

$ docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' sockshop-carts-db-1
invalid IP                       <-- 已无 IP，容器已脱离网络

$ docker exec sockshop-front-end-1 getent hosts carts-db
exit=2                           <-- 集群内 DNS 已无法解析 carts-db
```

**观察**：`carts-db` 既不在网络容器列表中，也无 IP，集群 DNS 解析返回失败。故障传播路径闭环。

### 2.8 `carts` 应用自身健康度（直连容器，绕开网关）

```
$ IP=172.19.0.2
$ curl http://$IP/health
{"health":[{"service":"carts","status":"OK","date":"2026-09-26T17:47:11.749Z"},
           {"service":"carts-db","status":"err","date":"2026-09-26T17:47:11.749Z"}]}

$ curl http://$IP/            -> HTTP 200  t=0.443s
$ curl http://$IP/carts       -> HTTP 404  t=0.007s   (无此路由，正常)
$ curl http://$IP/carts/1     -> HTTP 500  t=10.045s
$ curl http://$IP/actuator/health -> HTTP 404 t=0.098s
```

**观察（这是把假设 A 与 B 分开的决定性一条）**：
`carts` 应用**自己**报告 `carts: OK`、`carts-db: err`。
即应用进程存活且自检逻辑可用，唯一不健康的是它对 `carts-db` 的依赖。

### 2.9 上游日志（front-end）

```
$ docker logs sockshop-front-end-1 --tail 25
GET /cart      200  57.427 ms - -
GET /cart      500  10447.570 ms - -      <-- 首现时段
GET /catalogue 200  151.965 ms - -
GET /orders    500  8.106 ms - 44
GET /cart      500  10016.816 ms - -
GET /cart      500  10018.041 ms - -
GET /catalogue 200  13.232 ms - -
```

**观察**：
- front-end 只是在透传 `carts` 的 500，且耗时 10.0~10.4s，与 `carts` 内 10s 超时一致 →
  front-end / edge-router **不是根因**，是纯粹的转发受害方。
- edge-router（traefik）日志近期无相关新错误，末条为 2026-09-26 13:33Z 的版本检查告警（无关）。

### 2.10 时序基线（错误分布）

```
$ docker logs sockshop-carts-1 2>&1 | grep -E "^2026-.* ERROR" | grep -oE "^2026-[0-9]{2}-[0-9]{2} [0-9]{2}" | sort | uniq -c
     26 2026-09-25 08        <-- 更早一次同症状事件（见 §六）
      4 2026-09-26 17        <-- 本次事件
$ docker logs sockshop-carts-1 2>&1 | grep -cE "^2026-.* ERROR"
30
```

**观察**：**2026-09-25 09:00 至 2026-09-26 17:40 之间，`carts` 零 ERROR** —— 故障前基线干净。
`/cart` 的错误是**从 0 突增**，不存在渐进劣化过程（与「资源缓慢耗尽」的形态不符）。

---

## 三、指标查询与结果

Prometheus 地址：`http://localhost:9090`（本机隧道）。

### 3.1 采集目标盘点（重要盲区）

```
$ curl -s "http://localhost:9090/api/v1/targets"
scrapeUrl=http://node-exporter:9100/metrics   health=up
scrapeUrl=http://localhost:9090/metrics       health=up
```

```
$ curl -s "http://localhost:9090/api/v1/label/__name__/values"
（指标名仅为 node_* / go_* / prometheus_* / promhttp_* / process_*）
```

**结论：Prometheus 只抓取 node-exporter 与自身。**
不存在 `container_*` / `cadvisor_*` 等容器级指标，也不存在 `carts` / `carts-db` 的应用指标
（无 tomcat/http/jvm/mongo_exporter 类指标名）。

→ **数据源盲区确认**：调度岗要求的「`carts` 容器 `GET /cart` 成功率与延迟曲线」与
「`carts-db` 容器 CPU/内存/连接数曲线」**在 Prometheus 中无数据**。
本报告改用**直连 curl 实时探测（§2.3、2.8）+ 应用/网关访问日志（§2.6、2.9）**作为替代证据，
两者结论一致，但**确实无法给出历史曲线**。

### 3.2 主机资源（node-exporter，故障窗口前后）

```
$ curl "http://localhost:9090/api/v1/query?query=node_memory_MemAvailable_bytes"
node-exporter:9100   750428160   (715.7 MiB)

$ ...query=node_memory_MemTotal_bytes
node-exporter:9100   2058964992  (1963.4 MiB)

$ ...query=node_load1
node-exporter:9100   0.19
```

故障窗口内存时序（UTC，`node_memory_MemAvailable_bytes`）：

| 时间(UTC) | MemAvailable | 说明 |
| --- | --- | --- |
| 17:40:20 | 692.3 MB | 停机前 |
| **17:41:06** | — | **carts-db 停止** |
| 17:41:20 | 712.8 MB | 停机后内存**上升** |
| 17:45:20 | 719.8 MB | 持续平稳 |

`node_load1` 在 17:20~17:39 区间为 0~0.16，无尖峰。

```
$ df -h / ; df -i /
/dev/vda2   50G  16G  32G  33%  /
/dev/vda2   3276800 inodes, IUsed 225433, IUse% 7%
```

```
$ docker stats --no-stream
sockshop-carts-1    0.07%   183.8MiB / 1.918GiB      <-- carts 资源正常
sockshop-orders-1   0.07%   153.3MiB / 1.918GiB
...（其余服务均低负载）
```

**观察**：
- 内存**在故障后反而升高**（692 → 713 MB），正是 mongo 优雅退出后释放内存所致。
  若为 OOM/内存压力致死，内存应在故障**前**被压到低位且出现剧烈抖动，**未观察到**。
- 负载、磁盘（33%）、inode（7%）均无异常。→ **排除主机级资源耗尽**。

### 3.3 OOM 排查

```
$ sudo dmesg -T | grep -iE 'oom|killed process|out of memory'
（无输出）
```

**观察**：内核层面无 OOM Killer 记录，与 `OOMKilled=false` 互相印证。

---

## 四、根因假设验证（对应调度岗 A/B/C）

### 假设 A：`carts-db` 故障导致级联 → **是（成立）**，但故障性质需修正

| 调度岗要求验证的点 | 结果 | 证据 |
| --- | --- | --- |
| 存活 | 已退出（exited） | §2.1 `sockshop-carts-db-1 Exited (0)` |
| 重启次数 | **0**，且 `restart: always` 下**未**被拉起 | §2.2 `RestartCount=0`；§2.5 `stopping restart-manager` |
| 资源占用（CPU/内存） | 无异常；主机内存完好，无 OOM | §3.2 内存不降反升；§3.3 dmesg 无 OOM |
| 连接池是否耗尽 | **否** | §2.4 峰值并发连接 2 条，0 条 `too many connections` |
| DB 是否重启/OOM | **否**（是优雅停止） | §2.4 `signal 15` + `shutting down with code:0`；§2.2 `OOMKilled=false` |

**结论**：A 成立——`carts-db` 不可用确实级联造成 `/cart` 500。
**但必须修正故障性质**：不是「DB 崩溃/OOM/连接耗尽」，而是「DB 被**显式优雅停止**」。
这一字之差直接决定处置方式（见 §八）。

### 假设 B：`carts` 应用自身异常 → **否（不成立）**

| 调度岗要求验证的点 | 结果 | 证据 |
| --- | --- | --- |
| `GET /cart` 成功率 | 100% 失败（仅 `/cart` 路径） | §2.3 `/cart`=500；§2.9 front-end 连续 500 |
| 延迟曲线 | 固定 ~10.0s，**等于** mongo `serverSelectionTimeout` | §2.6 驱动配置 `10000 ms`；§2.3 `t=10.06s` |
| 是业务代码抛错还是纯下游阻塞 | **纯下游阻塞** | §2.6 异常为 `UnknownHostException: carts-db`，非业务逻辑 |
| 应用自身健康 | **OK** | §2.8 `/health` 返回 `carts: OK`、`carts-db: err` |
| 应用资源 | 正常 | §3.2 `183.8MiB / 0.07% CPU`，`RestartCount=0` |

**结论**：B 不成立。`carts` 进程、健康检查、非 DB 路由（`/` 返回 200）均正常；
它抛出的错误 100% 指向**下游不可达**，且错误信息是 DNS 解析失败而非业务异常。
「10s 固定延迟」不是应用变慢，而是驱动等待 `serverSelectionTimeout` 到期。

### 假设 C：近期变更引入 → **否（不成立，针对配置/发布变更）**

```
$ ls -la --time-style=full-iso .../deploy/docker-compose/docker-compose.yml
-rw-rw-r-- 1 ubuntu ubuntu 3757 2026-09-24 21:08:54 +0800 docker-compose.yml

$ cd /home/ubuntu/microservices-demo && git log --oneline -5
9dff06f Add deprecation notice
$ git status --porcelain
（无输出，工作区干净）
```

| 变更类型 | 结果 | 证据 |
| --- | --- | --- |
| 配置变更 | 无 | compose 文件 mtime 为 2026-09-24 21:08:54，距故障约 1.8 天，故障前无改动 |
| 发布/镜像变更 | 无 | `carts-db` 镜像仍为 `mongo:3.4`，compose `config-hash` 未变，容器 `StartedAt` 为 2026-09-25 |
| 依赖版本调整 | 无 | 无相关文件改动，git 工作区干净 |

**结论**：C 不成立。**不存在**配置/发布层面的变更与故障时间相关。
**但需补充**：存在一次**人为操作层面**的变更——01:41:06 的 `docker stop` 动作，
它不属「发布/配置变更」，却是**本次故障的直接触发动作**。此点应记入 C 的备注而非计入 C 的成立。

---

## 五、时间线（统一 +08:00）

| 时间 | 事件 | 证据来源 |
| --- | --- | --- |
| 2026-09-25 16:40:22 | `carts-db` 启动 | mongo 日志 / inspect |
| 2026-09-25 16:53:45 | `carts` 启动（此后持续运行 33h+） | inspect |
| 2026-09-25 09:00 ~ 2026-09-26 17:40 | **`carts` 零 ERROR，基线干净** | §2.10 |
| **2026-09-27 01:41:05** | 一次一次性 SSH 会话自 `112.32.139.19` 建立（密钥指纹与既有运维会话相同） | `/var/log/auth.log` |
| **2026-09-27 01:41:06.45** | `container kill signal=15` — `carts-db` 收到 SIGTERM | docker events |
| 2026-09-27 01:41:06.95 | `network disconnect sockshop_default` — `carts-db` 脱网 | docker events |
| 2026-09-27 01:41:06.97 | dockerd `stopping restart-manager` → `restart: always` 被主动解除 | journalctl |
| 2026-09-27 01:41:06.98 | `container stop` + `container die exitCode=0` | docker events |
| 2026-09-27 01:41:07 | 上述 SSH 会话断开（存活约 2 秒） | auth.log |
| **2026-09-27 01:41:15** | `carts` 驱动 monitor 线程首次报错（停止后约 9s，合 10s 心跳周期） | carts 日志 |
| **2026-09-27 01:43:31** | **首个用户请求级 ERROR（500）** | carts 日志 |
| 2026-09-27 01:43:31 起 | `/cart` 持续 500（含 10s 停顿），至今 | §2.3 |
| 2026-09-27 01:45:00 | 工单创建 | ticket.json |
| 2026-09-27 01:50:00 | 本报告取证时点，故障**仍在持续** | 本报告 |

因果链完整：**停止(01:41:06) → 脱网 → 驱动监控报错(01:41:15) → 首个 500(01:43:31) → 持续**。
停止动作**早于**首个 500 约 2.5 分钟，时序方向明确，排除「停止是处置动作」的可能。

---

## 六、关于「是否已自愈」的专门说明

**本故障未自愈**，取证时点（01:50）`carts-db` 仍为 `exited`，`/cart` 仍返回 500。

更重要的是，**本案可以从证据上排除「系统自愈」这一类解释**，理由是自愈场景与本案特征互斥：

| 特征 | 系统自愈（崩溃→自动重启）应有的样子 | 本案实测 |
| --- | --- | --- |
| 退出码 | 非 0（如 137=OOM/SIGKILL、1=异常） | **0** |
| 退出信号 | 多为 SIGKILL(9) 或崩溃 | **SIGTERM(15)**，且 mongo 记录了完整的优雅关停流程 |
| `container stop` 事件 | **不应出现** | **出现** |
| `RestartCount` | 会累加（曾重启过） | **0** |
| `restart: always` | 会按策略把容器拉回来 | **被 `stopping restart-manager` 主动解除，未被拉起** |
| OOMKilled / dmesg | 可能有 OOM 记录 | **均无** |

**判定**：本次是**外部主动的停止动作（大概率是故障注入演练）**，**不是系统自愈**，
也**不是**系统按 `restart` 策略自动恢复。因此**不适用**「自愈类」的处置建议
（即：不需要分析它为何自愈、不需要检查自愈是否掩盖了隐患）；
应按**「外部干预导致的服务中断」**处置——重点是**恢复服务**并**确认操作来源与授权**。

旁证（说明本环境存在人工注入故障的惯例）：
`~/.bash_history` 中含成对且带注释的注入/恢复命令，例如
`docker stop sockshop-carts-1   # 注入故障` 与 `docker start sockshop-carts-1   # 恢复`，
以及 `docker start sockshop-carts-db-1`。
另外 2026-09-25 08:17 曾发生**同症状、同异常类型**（`UnknownHostException: carts-db`）的一次事件，
说明「`carts-db` 不可达 → `/cart` 500」是本环境可复现的固定故障模式。

> **重要限定**：`~/.bash_history` 的 mtime 为 **2026-09-25 16:54:23**，
> 即本次 01:41:06 的 `docker stop sockshop-carts-db-1` **并未写入该文件**
> （交互式 shell 会话尚未退出、history 未 flush）。
> 因此上述 history 只能证明「环境有此类操作惯例」，**不能**作为本次动作的直接书证。

---

## 七、未能证实 / 数据源无数据的部分

1. **无法给出 `carts` 的成功率与延迟历史曲线**（调度岗明确要求项）。
   原因：Prometheus 仅抓取 node-exporter 与自身，无 cAdvisor、无应用指标
   （§3.1 已实测确认为空）。已用实时 curl + 访问日志替代，但**替代不了历史曲线**。
2. **无法给出 `carts-db` 容器的 CPU/内存/连接数历史曲线**（调度岗明确要求项）。
   同上，无容器级指标源。连接数只能用 mongo 自身日志间接推断（峰值并发 2 条）。
   本报告已明确标注此为**该数据源无数据**，而非「数值为正常」。
3. **无法证实停止动作的发起者与意图**。
   仅有相关性证据：01:41:05~01:41:07 有一次一次性 SSH 会话，且恰好夹住 01:41:06.45 的停止事件。
   Docker 不记录 API 调用方身份，`sudo` 审计中亦无对应 `docker stop` 记录，
   `bash_history` 未包含该命令。**故「谁停的、为何停」属推测，不予认定。**
   （旁注：取证时 `last` 显示另有 `106.55.203.62` 的会话在 01:35 建立，`112.32.139.19` 的会话在 01:36/01:37 建立；
   但均无法与具体命令关联。）
4. **未能证实 `carts-db` 的数据是否完好**。容器已停止，未做（也不应做）任何挂载读取类操作。
   停机为优雅关停（WiredTiger 正常 shutdown，`removing fs lock`），**推测**数据损坏风险低，但**未证实**。
5. **未能证实故障是否影响下单/支付主链路**。`/orders` 亦返回 500，但耗时为 8ms / 0.4ms，
   与 `/cart` 的 10s 超时形态**明显不同**，且 orders 依赖的是 `orders-db`（仍在运行）。
   故**不能**认定 `/orders` 500 由 `carts-db` 引起，也**不能**认定其为既有历史问题——**待单独排查**。
   调度岗「若波及下单/登录等主链路应升 P0」的升级判据，当前**证据不足以判定**：
   `/login` 401 属未带凭证的正常响应，`/catalogue` 200 正常。
6. **未能证实 2026-09-25 08:17 那次日事件与本次是否为同一触发原因**。
   两次症状相同（`UnknownHostException: carts-db`），但上次发生在 `carts-db` 启动（16:40）
   **之前**，属「DB 尚未就绪」的时序问题，与本次「DB 运行中被停止」不同源。

---

## 八、处置建议（供处置岗参考，本岗不执行）

> 本岗为只读岗位，未执行任何启停操作。以下仅为建议方向。

1. **恢复服务（需审批）**：`docker start sockshop-carts-db-1` 即可恢复（数据卷未损、优雅停机）。
   恢复后应验证 `carts` 的 `/health` 中 `carts-db` 由 `err` 转 `OK`，以及 `/cart` 回到 200。
   注：`carts` 的 mongo 驱动为 `SINGLE` 模式，DB 回来后驱动 monitor 线程会自动重连，
   **预计无需重启 `carts`**；若 1 分钟后仍未恢复，再考虑重启 `carts`。
2. **操作来源确认**：本次为外部主动停止，非系统自愈，应确认是否为计划内演练；
   若非计划内，需核查 01:41 前后 `112.32.139.19` / `106.55.203.62` 的操作记录与授权。
3. **监控盲区补齐（治本优先级最高）**：
   本次 `/cart` 的成功率与延迟**没有任何指标可查**，`carts-db` 的资源与连接数同样无数据，
   导致只能靠事后翻日志定界。建议接入 cAdvisor（容器级指标）与
   应用指标暴露（carts 为 Spring Boot，已有 actuator，可加 micrometer/prometheus 端点），
   使「上游应用异常」与「下游依赖不可达」能在指标层被直接区分。
4. **告警规则**：现有 Prometheus 对 `carts` / `carts-db` 的「容器 down」「/cart 5xx 率」无任何规则，
   用户反馈成为唯一发现渠道。建议增加容器运行状态与关键路径可用性告警。
5. **不建议**将本次定性为「资源耗尽」或「应用缺陷」而去做扩容或改代码——证据不支持，
   属于错误方向。

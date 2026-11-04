# 症状探针补丁 · 部署说明

目标：把恢复验证从「等告警变 resolved」改成「直接查症状」。
解决演练里 3 张工单卡在「已批准」的问题（P0-1）。

## 0. 包里有什么

```
app/recovery.py                    新增，20 条探针 + RecoveryChecker
app/api/recovery_routes.py         新增，/api/recovery/*
deploy/recovery_patch/patch_recovery.py   服务器上的应用脚本（带备份/回滚）
deploy/recovery_patch/verify_recovery.sh  部署后自检
```

## 1. 上传

在**你的 Windows 机器**上（能连服务器的那台）：

```powershell
scp aiops-recovery-patch-20261104.tar.gz root@47.99.2.222:/tmp/
```

## 2. 解压并 dry-run

```bash
cd /tmp && tar xzf aiops-recovery-patch-20261104.tar.gz -C /tmp/aiops-patch
cd /tmp/aiops-patch
python3 deploy/recovery_patch/patch_recovery.py --root /root/aiops --dry-run
```

**先看输出。** 正常应该长这样：

```
[NEW] app/recovery.py
[NEW] app/api/recovery_routes.py
[PATCH] app/config.py：recovery_interval_s
[PATCH] app/main.py：recovery_router
[PATCH] app/main.py：include_router(recovery_router)
[PATCH] app/api/team_routes.py：auto_check_field
[WOULD APPLY] app/api/team_routes.py：auto_check
```

如果出现 `[SKIP] ... 锚点不匹配`，说明服务器版本和本地不同。
**不要强行覆盖**，按第 6 节手工合并，或者先跳过那一条（其余照样能生效）。

## 3. 应用

```bash
cp -a /root/aiops /root/aiops-code-backup-$(date +%Y%m%d-%H%M).tgz  # 整包备份（可选但建议）
python3 deploy/recovery_patch/patch_recovery.py --root /root/aiops --apply
```

脚本会自动把每个被改的文件备份成 `xxx.py.bak-YYYYmmdd-HHMMSS`。

## 4. 重启与自检

```bash
cd /root/aiops
python3 -m compileall -q app && echo "syntax ok"
systemctl restart aiops-platform
sleep 2
bash /tmp/aiops-patch/deploy/recovery_patch/verify_recovery.sh /root/aiops
```

期望：

- `/health` → 200
- `probes count` → 20
- `CpuUsageHigh` 的 check 返回 `passed: true`（CPU 正常时）
- `systemctl is-active` → active

## 5. 把三张卡单关掉

对每张卡住的工单，先单独跑探针（不关单，只看结果）：

```bash
TOKEN=$(grep ^ACCESS_TOKEN= /root/aiops/.env | cut -d= -f2-)

curl -s -H "X-Access-Token: $TOKEN" -H "Content-Type: application/json" \
  -X POST http://127.0.0.1:8000/api/recovery/check \
  -d '{"alertname":"IowaitHigh","max_wait_s":60,"interval_s":10}'
```

返回 `passed: true` 后，再带 `auto_check` 关单：

```bash
curl -s -H "X-Access-Token: $TOKEN" -H "Content-Type: application/json" \
  -X POST http://127.0.0.1:8000/api/team/<case_id>/verification \
  -d '{"actor":"值班长","auto_check":true,"alertname":"IowaitHigh"}'
```

> 如果 `team_routes.py` 那一步被 SKIP 了，这个接口不会认 `auto_check`。
> 那就退一步：用 `/api/recovery/check` 拿到结果，把 `observed/threshold`
> 手工填进 `verification` 字段，再走原来的关单接口。

## 6. 手工合并（仅在锚点不匹配时）

只需要改 `app/api/team_routes.py` 两处。

**① `VerificationRequest` 加两个字段**

```python
    auto_check: bool = Field(default=False, description="自动跑恢复探针")
    alertname: str = Field(default="", max_length=128, description="auto_check 时的告警名")
```

**② `verify_step` 里，把这一行**

```python
    if req.passed and not req.verification:
```

**替换成**

```python
    if req.passed and not req.verification and not req.auto_check:
        raise HTTPException(status_code=422, detail="verification 不能为空：没有依据的关单不算关单")

    if req.auto_check and req.passed:
        if not req.alertname:
            raise HTTPException(status_code=422, detail="auto_check 需要提供 alertname")
        from app.recovery import RecoveryChecker
        from tools.prometheus import PrometheusClient
        from app.config import get_settings

        result = await RecoveryChecker(
            PrometheusClient(),
            interval_s=get_settings().recovery_interval_s,
            max_wait_s=get_settings().recovery_max_wait_s,
        ).wait_recovered(req.alertname)
        if not result.passed:
            raise HTTPException(status_code=409, detail=f"自动恢复验证未通过：{result.reason}")
        req.verification = {**(req.verification or {}), "auto_check": result.to_dict()}
```

## 7. 回滚

```bash
python3 deploy/recovery_patch/patch_recovery.py --root /root/aiops --rollback
systemctl restart aiops-platform
```

会恢复所有 `.bak-*`。新增的两个文件不会被删（它们不影响旧逻辑）。

## 8. 阈值覆盖

探针默认阈值是保守值（CPU 80%、磁盘 85%、load5 4）。
按机器基线覆盖，别改代码：

```bash
# /etc/systemd/system/aiops-platform.service 的 Environment= 里加
Environment=RECOVERY_PROBE_OVERRIDES={"CpuUsageHigh":{"threshold":70},"LoadAverageHigh":{"threshold":6}}
```

**注意变量名没有 AIOPS_ 前缀**：项目 `Settings` 没配 `env_prefix`，
字段 `recovery_interval_s` → `RECOVERY_INTERVAL_S`。

## 9. 已知边界

- 探针查的是 Prometheus；如果 Prometheus 本身挂了，所有探针会失败 → 判「未恢复」，
  这是保守但正确的选择（不会假通过）。
- `ScrapeTargetSlow` 的阈值默认 1 秒；如果你的抓取本来就要 1.2 秒，请覆盖。
- 没有探针的告警会回退到「等 resolved」，预算按 `range + for + 评估周期` 自动算，
  不再写死 180 秒。

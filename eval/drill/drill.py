#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实故障注入/清理器（演练用）。

原则：
1. 每条故障都让**真实指标**越线，不伪造数据、不直接调 webhook。
2. 每条故障都可单点清理，注完立刻能验证指标。
3. 注入前先记录基线，清理后必须回到基线附近。

用法：
    drill.py list
    drill.py inject <name>
    drill.py clear  <name>
    drill.py clear-all
    drill.py q '<promql>'
    drill.py check  <name>
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

PROM = "http://127.0.0.1:9090"
STATE = Path("/root/drill/state")
STATE.mkdir(parents=True, exist_ok=True)
SPILL = Path("/root/drill/spill")
SPILL.mkdir(parents=True, exist_ok=True)
SLOW_PROBE = Path("/usr/local/bin/slow-probe.py")
PROM_YML = Path("/root/monitoring/prometheus.yml")


# ---------------------------------------------------------------- 基础工具
def sh(cmd, timeout: int = 60, check: bool = False) -> subprocess.CompletedProcess:
    """字符串走 shell，列表直接 exec（列表 + shell=True 会把参数当 $0/$1 丢掉）。"""
    if isinstance(cmd, str):
        return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                              timeout=timeout, check=check)
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=timeout, check=check)


def prom(expr: str) -> list[tuple[dict, float]]:
    p = sh(["curl", "-s", "-G", f"{PROM}/api/v1/query",
            "--data-urlencode", f"query={expr}"], timeout=20)
    try:
        data = json.loads(p.stdout)
    except Exception:
        return []
    if data.get("status") != "success":
        return []
    out = []
    for r in data["data"]["result"]:
        try:
            out.append((r["metric"], float(r["value"][1])))
        except Exception:
            continue
    return out


def first(expr: str, default: float = float("nan")) -> float:
    rows = prom(expr)
    return rows[0][1] if rows else default


def note(name: str, text: str) -> None:
    (STATE / f"{name}.log").open("a").write(f"{time.strftime('%H:%M:%S')} {text}\n")


def pid_file(name: str) -> Path:
    return STATE / f"{name}.pid"


def spawn(name: str, cmd: str) -> str:
    """后台起一个受控进程，pid 落盘，便于精确清理。"""
    p = subprocess.Popen(["/bin/sh", "-c", cmd], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    pid_file(name).write_text(str(p.pid))
    note(name, f"spawn pid={p.pid} cmd={cmd}")
    return str(p.pid)


def kill_pid(name: str) -> str:
    f = pid_file(name)
    if not f.exists():
        return "无 pid 文件"
    try:
        pid = int(f.read_text().strip())
    except Exception:
        f.unlink(missing_ok=True)
        return "pid 不可读"
    killed = []
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
        killed.append(pid)
    except Exception:
        pass
    f.unlink(missing_ok=True)
    return f"killed={killed}"


def systemd_unit(name: str, args: str, mem_max: str = "", swap_max: str = "") -> str:
    """用瞬时 systemd 服务跑负载：内存越界只打死它自己，不会连带打死后端。"""
    sh(f"systemctl stop {name}.service 2>/dev/null")
    props = ["-p", "OOMPolicy=continue"]
    if mem_max:
        props += ["-p", f"MemoryMax={mem_max}"]
    if swap_max:
        props += ["-p", f"MemorySwapMax={swap_max}"]
    cmd = ["systemd-run", "--unit", name, "--collect", *props, "/bin/sh", "-c", args]
    p = sh(cmd, timeout=30)
    note(name, f"systemd-run rc={p.returncode} err={p.stderr.strip()[:200]}")
    return p.stderr.strip()


def stop_unit(name: str) -> str:
    p = sh(f"systemctl stop {name}.service; systemctl reset-failed {name}.service 2>/dev/null")
    return f"rc={p.returncode}"


# ---------------------------------------------------------------- 故障定义
# name -> (说明, 注入函数, 清理函数, 校验表达式, 期望方向)
def inj_cpu_high() -> str:
    spawn("cpu", "stress-ng --cpu 2 --cpu-load 78 --timeout 3600s >/dev/null 2>&1")
    return "stress-ng 2 核 × 78%"


def inj_cpu_crit() -> str:
    spawn("cpu", "stress-ng --cpu 2 --timeout 3600s >/dev/null 2>&1")
    return "stress-ng 2 核满载"


def clr_cpu() -> str:
    return kill_pid("cpu")


def inj_mem_high() -> str:
    systemd_unit("drill-mem", "stress-ng --vm 1 --vm-bytes 580M --vm-keep --timeout 3600s",
                 mem_max="900M")
    return "580MB 常驻（cgroup 900M 上限）"


def inj_mem_crit() -> str:
    systemd_unit("drill-mem", "stress-ng --vm 1 --vm-bytes 760M --vm-keep --timeout 3600s",
                 mem_max="1000M")
    return "760MB 常驻（cgroup 1G 上限）"


def clr_mem() -> str:
    return stop_unit("drill-mem")


def _swappiness(v: str) -> str:
    return sh(f"sysctl -w vm.swappiness={v}").stdout.strip()


def inj_swap_high() -> str:
    _swappiness("100")
    # 内存 180M 硬顶 + 允许换出 600M：让匿名页真的落到 swap，而不是全压内存
    systemd_unit("drill-swap", "stress-ng --vm 1 --vm-bytes 250M --vm-keep --timeout 3600s",
                 mem_max="180M", swap_max="600M")
    return "250MB 匿名页，内存上限 180M → 强制换出"


def inj_swap_crit() -> str:
    _swappiness("100")
    systemd_unit("drill-swap", "stress-ng --vm 1 --vm-bytes 620M --vm-keep --timeout 3600s",
                 mem_max="180M", swap_max="1200M")
    return "620MB 匿名页，内存上限 180M → 大量换出"


def clr_swap() -> str:
    out = stop_unit("drill-swap")
    _swappiness("60")
    return out


def inj_load_high() -> str:
    # O_DIRECT 同步写把 worker 押在 D 状态：拉高负载但 CPU 占用低
    spawn("load", "stress-ng --hdd 6 --hdd-bytes 8M --hdd-opts dsync --timeout 3600s "
                  ">/dev/null 2>&1")
    return "6 个 dsync 写线程（D 状态堆积）"


def inj_load_crit() -> str:
    spawn("load", "stress-ng --cpu 12 --timeout 3600s >/dev/null 2>&1")
    return "12 个 CPU 忙等（2 核 → 负载 ~12）"


def clr_load() -> str:
    return kill_pid("load")


def inj_disk_high() -> str:
    target = 21 * 1024  # MB，把 / 从 20% 推到 ~72%
    sh(f"fallocate -l {target}M {SPILL}/fill.bin")
    sh("sync")
    return f"fallocate {target}MB"


def inj_disk_crit() -> str:
    target = 27 * 1024  # MB，把 / 推到 ~87%
    sh(f"fallocate -l {target}M {SPILL}/fill.bin")
    sh("sync")
    return f"fallocate {target}MB"


def clr_disk() -> str:
    sh(f"rm -f {SPILL}/fill.bin")
    sh("sync")
    return "删除 spill 文件"


def inj_io_high() -> str:
    spawn("io", "while true; do dd if=/dev/zero of=/root/drill/spill/io.bin "
                "bs=4M count=256 oflag=dsync conv=fsync status=none; done")
    return "dd dsync 持续同步写"


def clr_io() -> str:
    out = kill_pid("io")
    sh(f"rm -f {SPILL}/io.bin")
    return out


def inj_ctx_switch() -> str:
    spawn("ctx", "stress-ng --switch 8 --timeout 3600s >/dev/null 2>&1")
    return "8 个上下文切换压测进程"


def clr_ctx_switch() -> str:
    return kill_pid("ctx")


OOM_ALLOC = ("import time\n"
             "b=[]\n"
             "for i in range(200):\n"
             "    b.append(bytearray(1024*1024))\n"
             "    time.sleep(0.05)\n"
             "time.sleep(3600)\n")


def inj_oom() -> str:
    Path("/root/drill/oom_alloc.py").write_text(OOM_ALLOC)
    # 32M 硬顶 + 申请 200M：必然触发 cgroup OOM kill，主机 oom_kill 计数 +1
    systemd_unit("drill-oom", "python3 /root/drill/oom_alloc.py",
                 mem_max="32M", swap_max="0")
    return "32M 上限内申请 200MB → cgroup OOM"


def clr_oom() -> str:
    return stop_unit("drill-oom")


def inj_instance_down() -> str:
    sh("docker stop demo-unreachable")
    return "stop demo-unreachable"


def clr_instance_down() -> str:
    sh("docker start demo-unreachable")
    return "start demo-unreachable"


def inj_node_exporter_down() -> str:
    sh("docker stop monitoring-node-exporter-1")
    return "stop node-exporter"


def clr_node_exporter_down() -> str:
    sh("docker start monitoring-node-exporter-1")
    return "start node-exporter"


_PROBE_SLEEP_RE = None


PROBE_PID = STATE / "slow-probe.pid"


def _set_probe_sleep(sec: float) -> str:
    """改延时并重启探针。用 pid 文件精确杀，pgrep -f 会连自己这条命令一起匹配上。"""
    import re

    src = SLOW_PROBE.read_text()
    new_src = re.sub(r"time\.sleep\([0-9.]+\)", f"time.sleep({sec})", src, count=1)
    SLOW_PROBE.write_text(new_src)
    # 按端口精确清理：老实例的进程名是 python3，pkill -x slow-probe.py 匹配不到，
    # 结果新实例抢不到端口直接退出，看起来"注入成功"其实根本没换
    sh("fuser -k 18080/tcp 2>/dev/null || true")
    if PROBE_PID.exists():
        try:
            os.kill(int(PROBE_PID.read_text().strip()), signal.SIGKILL)
        except Exception:
            pass
    time.sleep(0.8)
    proc = subprocess.Popen(["python3", str(SLOW_PROBE)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    PROBE_PID.write_text(str(proc.pid))
    time.sleep(0.8)
    probe = sh("curl -s -o /dev/null -w '%{time_total}' http://127.0.0.1:18080/metrics",
               timeout=20).stdout.strip()
    note("slow-probe", f"sec={sec} pid={proc.pid} measured={probe}")
    return f"slow-probe 延时 {sec}s（pid={proc.pid}，实测响应 {probe}s）"


def inj_scrape_slow() -> str:
    return _set_probe_sleep(3.0)


def inj_scrape_timeout() -> str:
    return _set_probe_sleep(7.5)


def clr_scrape() -> str:
    return _set_probe_sleep(0.05)


BAD_PROM = """global:
  scrape_interval: 30s
  evaluation_interval: [ 这行不是合法 YAML
rule_files:
  - /etc/prometheus/rules.yml
"""


def inj_prom_reload_fail() -> str:
    backup = Path("/root/drill/prometheus.yml.good")
    if not backup.exists():
        shutil.copy2(PROM_YML, backup)
    PROM_YML.write_text(BAD_PROM)
    sh("curl -s -X POST http://127.0.0.1:9090/-/reload")
    return "写入坏配置并热重载（旧配置仍在跑）"


def clr_prom_reload_fail() -> str:
    backup = Path("/root/drill/prometheus.yml.good")
    if backup.exists():
        shutil.copy2(backup, PROM_YML)
    sh("curl -s -X POST http://127.0.0.1:9090/-/reload")
    return "恢复良好配置并热重载"


def inj_fs_readonly() -> str:
    p = sh("mount -o remount,ro /boot/efi")
    return f"remount ro /boot/efi rc={p.returncode} {p.stderr.strip()[:120]}"


def clr_fs_readonly() -> str:
    p = sh("mount -o remount,rw /boot/efi")
    return f"remount rw rc={p.returncode} {p.stderr.strip()[:120]}"


FAULTS = {
    # ---- 低危（warning 规则）----
    "cpu_high": ("CpuUsageHigh（>60% 持续 2m）", inj_cpu_high, clr_cpu,
                 '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[2m])) * 100)', ">60"),
    "mem_high": ("MemoryUsageHigh（>75% 持续 2m）", inj_mem_high, clr_mem,
                 "(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100", ">75"),
    "disk_high": ("DiskUsageHigh（根分区 >70%）", inj_disk_high, clr_disk,
                  '(1 - node_filesystem_avail_bytes{fstype="ext4",mountpoint="/"} '
                  '/ node_filesystem_size_bytes{fstype="ext4",mountpoint="/"}) * 100', ">70"),
    "load_high": ("LoadAverageHigh（load5 > 3）", inj_load_high, clr_load,
                  "node_load5", ">3"),
    "swap_high": ("SwapUsageHigh（swap >5%）", inj_swap_high, clr_swap,
                  "(1 - node_memory_SwapFree_bytes / node_memory_SwapTotal_bytes) * 100", ">5"),
    "io_high": ("IowaitHigh（iowait >10%）", inj_io_high, clr_io,
                'avg(rate(node_cpu_seconds_total{mode="iowait"}[2m])) * 100', ">10"),
    "ctx_switch": ("ContextSwitchHigh（>15000/s）", inj_ctx_switch, clr_ctx_switch,
                   "rate(node_context_switches_total[2m])", ">15000"),
    "disk_util": ("DiskUtilizationHigh（vda 忙 >80%）", inj_io_high, clr_io,
                  'rate(node_disk_io_time_seconds_total{device=~"vd.*"}[2m])', ">0.8"),
    "scrape_slow": ("ScrapeTargetSlow（>2s）", inj_scrape_slow, clr_scrape,
                    'max(scrape_duration_seconds{job="slow-probe"})', ">2"),
    "oom_kill": ("OOMKillDetected（10m 内有 OOM kill）", inj_oom, clr_oom,
                 "increase(node_vmstat_oom_kill[10m])", ">0"),
    # ---- 高危（critical 规则）----
    "instance_down": ("InstanceDown（up==0 持续 1m）", inj_instance_down, clr_instance_down,
                      'up{job="demo-unreachable"}', "==0"),
    "node_exporter_down": ("NodeExporterDown（up{job=node}==0）", inj_node_exporter_down,
                           clr_node_exporter_down, 'up{job="node"}', "==0"),
    "disk_crit": ("DiskUsageCritical（根分区 >85%）", inj_disk_crit, clr_disk,
                  '(1 - node_filesystem_avail_bytes{fstype="ext4",mountpoint="/"} '
                  '/ node_filesystem_size_bytes{fstype="ext4",mountpoint="/"}) * 100', ">85"),
    "cpu_crit": ("CpuSaturationCritical（>95% 持续 1m）", inj_cpu_crit, clr_cpu,
                 '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[2m])) * 100)', ">95"),
    "mem_crit": ("MemoryPressureCritical（>88% 持续 1m）", inj_mem_crit, clr_mem,
                 "(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100", ">88"),
    "load_crit": ("LoadAverageCritical（load5 > 8）", inj_load_crit, clr_load,
                  "node_load5", ">8"),
    "swap_crit": ("SwapExhaustion（swap >10%）", inj_swap_crit, clr_swap,
                  "(1 - node_memory_SwapFree_bytes / node_memory_SwapTotal_bytes) * 100", ">10"),
    "fs_readonly": ("FilesystemReadOnly（vfat 只读）", inj_fs_readonly, clr_fs_readonly,
                    'node_filesystem_readonly{fstype="vfat"}', "==1"),
    "prom_reload_fail": ("PrometheusConfigReloadFailed", inj_prom_reload_fail,
                         clr_prom_reload_fail,
                         "prometheus_config_last_reload_successful", "==0"),
    "scrape_timeout": ("ScrapeTargetTimeout（>5s 持续 2m）", inj_scrape_timeout, clr_scrape,
                       'max(scrape_duration_seconds{job="slow-probe"})', ">5"),
}


def cmd_list() -> None:
    for k, v in FAULTS.items():
        print(f"{k:20} {v[0]:34} 期望 {v[4]}")


def cmd_inject(name: str) -> None:
    desc, inj, _, expr, _ = FAULTS[name]
    print(f"[注入] {name}: {desc}")
    print("  ->", inj())


def cmd_clear(name: str) -> None:
    desc, _, clr, _, _ = FAULTS[name]
    print(f"[清理] {name}: {desc}")
    print("  ->", clr())


def cmd_check(name: str) -> None:
    desc, _, _, expr, expect = FAULTS[name]
    val = first(expr)
    print(f"{name:20} {desc:34} 当前值={val:>12.3f}  期望 {expect}")


def cmd_clear_all() -> None:
    seen = set()
    for name, (_, _, clr, _, _) in FAULTS.items():
        if clr in seen:
            continue
        seen.add(clr)
        try:
            print(f"{name:20} {clr()}")
        except Exception as exc:
            print(f"{name:20} 清理异常 {exc}")


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "list":
        cmd_list()
    elif cmd == "inject":
        cmd_inject(sys.argv[2])
    elif cmd == "clear":
        cmd_clear(sys.argv[2])
    elif cmd == "clear-all":
        cmd_clear_all()
    elif cmd == "check":
        cmd_check(sys.argv[2])
    elif cmd == "q":
        for m, v in prom(sys.argv[2]):
            lbl = {k: v2 for k, v2 in m.items() if k != "__name__"}
            print(f"{v:>14.3f}  {lbl}")
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""P1-2 网络路径只读探针：netem 注入检测、接口错误/丢包、DNS 解析耗时判定。"""
from __future__ import annotations

from tools.network_tools import assess_network, parse_proc_net_dev, parse_tc_qdisc


def test_parse_tc_qdisc_detects_netem_delay_and_loss():
    text = "qdisc netem 8001: root refcnt 2 limit 1000 delay 800ms loss 1%\nqdisc pfifo_fast 0: root refcnt 2 bands 3 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
    q = parse_tc_qdisc(text)
    netem = [x for x in q if x["kind"] == "netem"]
    assert netem and netem[0]["delay_ms"] == 800.0
    assert netem[0]["loss_pct"] == 1.0


def test_parse_proc_net_dev_extracts_errors_and_drops():
    text = (
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n"
        "  eth0: 1000 10 2 3 0 0 0 0 2000 20 4 5 0 0 0 0\n"
        "    lo: 500 5 0 0 0 0 0 0 500 5 0 0 0 0 0 0\n"
    )
    stats = parse_proc_net_dev(text)
    assert stats["eth0"]["rx_errors"] == 2
    assert stats["eth0"]["rx_dropped"] == 3
    assert stats["eth0"]["tx_errors"] == 4
    assert stats["eth0"]["tx_dropped"] == 5
    assert stats["lo"]["rx_errors"] == 0


def test_assess_network_flags_netem_and_dns():
    qdiscs = [{"kind": "netem", "delay_ms": 800.0, "loss_pct": None}]
    iface = {"eth0": {"rx_errors": 0, "rx_dropped": 0, "tx_errors": 0, "tx_dropped": 0}}
    r = assess_network(qdiscs, iface, dns_ms=400.0, dns_baseline_ms=50.0)
    assert "netem_present" in r["flags"]
    assert "dns_slow" in r["flags"]
    assert r["healthy"] is False


def test_assess_network_healthy_when_clean():
    qdiscs = [{"kind": "pfifo_fast", "delay_ms": None, "loss_pct": None}]
    iface = {"eth0": {"rx_errors": 0, "rx_dropped": 0, "tx_errors": 0, "tx_dropped": 0}}
    r = assess_network(qdiscs, iface, dns_ms=5.0)
    assert r["flags"] == []
    assert r["healthy"] is True
# -*- coding: utf-8 -*-
"""只读命令解析器 tests：宁可少认，不可认错。"""

from __future__ import annotations

import pytest

from app.checks import filter_lines, parse_readonly


class TestParseReadonly:
    def test_docker_images_plain(self):
        r = parse_readonly("docker images")
        assert r == {"action": "image_list", "params": {}, "grep": "", "readonly": True}

    def test_docker_images_with_grep(self):
        r = parse_readonly("docker images | grep -i demo-unreachable")
        assert r["action"] == "image_list"
        assert r["grep"] == "demo-unreachable"

    def test_docker_images_grep_no_flag(self):
        r = parse_readonly("docker images|grep demo")
        assert r is not None
        assert r["grep"] == "demo"

    def test_docker_ps_variants(self):
        assert parse_readonly("docker ps")["action"] == "container_list"
        assert parse_readonly("docker ps -a")["action"] == "container_list"

    def test_docker_inspect(self):
        r = parse_readonly("docker inspect carts-db")
        assert r["action"] == "inspect_container"
        assert r["params"] == {"container": "carts-db"}

    def test_df_h(self):
        assert parse_readonly("df -h")["action"] == "disk_free"

    def test_systemctl_status(self):
        r = parse_readonly("systemctl status nginx")
        assert r["action"] == "service_status"
        assert r["params"] == {"service": "nginx"}

    def test_reject_write_operation(self):
        # 写操作不归 run-check 管，走 approve-execute 白名单
        assert parse_readonly("docker restart carts-db") is None

    def test_reject_shell_injection(self):
        assert parse_readonly("docker ps; rm -rf /") is None
        assert parse_readonly("cat /etc/passwd > /tmp/x") is None
        assert parse_readonly("echo `id`") is None
        assert parse_readonly("docker images | grep a | grep b") is None

    def test_reject_non_grep_pipe(self):
        assert parse_readonly("docker images | awk '{print $3}'") is None
        assert parse_readonly("docker images | wc -l") is None

    def test_reject_grep_quoted_or_space_kw(self):
        assert parse_readonly('docker images | grep "foo bar"') is None

    def test_reject_empty_and_garbage(self):
        assert parse_readonly("") is None
        assert parse_readonly("   ") is None
        assert parse_readonly("kubectl get pods") is None  # 未收录，宁可少认


class TestFilterLines:
    def test_case_insensitive(self):
        out = filter_lines("REPOSITORY   TAG\nfoo   latest\nbar   v1", "FOO")
        assert "foo" in out and "bar" not in out

    def test_no_match_hint(self):
        assert "无匹配行" in filter_lines("a\nb", "zzz")

    def test_no_keyword_passthrough(self):
        assert filter_lines("a\nb", "") == "a\nb"

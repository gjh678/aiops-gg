"""Wiki 草稿/发布到私有检索的闭环。"""

from __future__ import annotations

from app.knowledge_store import KnowledgeStore


def test_wiki_draft_publish_search_and_delete(tmp_path):
    store = KnowledgeStore(tmp_path / "kb.db", tmp_path / "uploads")
    page = store.create_wiki(
        tenant_id="tenant-a",
        owner_id="alice",
        title="CPU 排查",
        content="## CPU 排查\n\n先看 load，再看 CPU 使用率，最后检查进程。",
        source_refs=["runbook/cpu.md"],
    )
    assert page["status"] == "draft"
    assert store.search("tenant-a", "CPU") == []

    published = store.publish_wiki("tenant-a", page["id"])
    assert published is not None
    assert published["status"] == "published"
    hits = store.search("tenant-a", "CPU")
    assert hits
    assert "CPU" in hits[0].text

    assert store.delete_wiki("tenant-a", page["id"]) is True
    assert store.search("tenant-a", "CPU") == []

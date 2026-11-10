"""聊天会话存储与文档检索。"""

from __future__ import annotations

from app.chat_service import ChatKnowledge
from app.chat_store import ChatStore


def test_chat_store_history(tmp_path):
    store = ChatStore(tmp_path / "chat.db")
    conv = store.create_conversation("client-a", "新会话")
    cid = conv["id"]
    store.add_message(cid, "user", "自动诊断怎么开启？")
    store.add_message(cid, "assistant", "改 .env 后重启。", citations=[{"index": 1, "source": "docs/08.md"}])

    listed = store.list_conversations("client-a")
    assert len(listed) == 1
    assert listed[0]["message_count"] == 2
    assert listed[0]["title"] == "自动诊断怎么开启？"

    loaded = store.get_conversation(cid, "client-a")
    assert loaded is not None
    assert len(loaded["messages"]) == 2
    assert loaded["messages"][1]["citations"][0]["source"] == "docs/08.md"

    assert store.delete_conversation(cid, "client-a") is True
    assert store.get_conversation(cid, "client-a") is None


def test_chat_knowledge_finds_system_docs():
    knowledge = ChatKnowledge()
    hits = knowledge.search("自动诊断 worker 怎么开启", top_k=3)
    assert hits
    assert any("系统助手与自动诊断" in h.source for h in hits)

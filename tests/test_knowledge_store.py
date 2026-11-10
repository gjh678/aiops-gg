"""租户身份与私有知识库隔离测试。"""

from app.identity import IdentityStore
from app.knowledge_store import KnowledgeStore


def test_identity_token_resolves_tenant(tmp_path):
    store = IdentityStore(tmp_path / "tenants.db")
    raw = store.create_tenant("acme", "Acme 客户", token="test-token-acme")
    identity = store.resolve(raw)
    assert identity is not None
    assert identity.tenant_id == "acme"
    assert store.resolve("wrong-token") is None


def test_knowledge_is_tenant_scoped(tmp_path):
    store = KnowledgeStore(tmp_path / "kb.db", tmp_path / "uploads")
    store.ingest_text(
        tenant_id="acme", owner_id="u1", title="Acme 网络",
        text="## 网关\n客户 A 的网关是 10.0.0.1。",
    )
    store.ingest_text(
        tenant_id="beta", owner_id="u2", title="Beta 网络",
        text="## 网关\n客户 B 的网关是 10.0.0.2。",
    )

    acme_hits = store.search("acme", "网关", top_k=5)
    beta_hits = store.search("beta", "网关", top_k=5)
    assert any("10.0.0.1" in hit.text for hit in acme_hits)
    assert all("10.0.0.2" not in hit.text for hit in acme_hits)
    assert any("10.0.0.2" in hit.text for hit in beta_hits)
    assert all("10.0.0.1" not in hit.text for hit in beta_hits)


def test_duplicate_document_is_not_reindexed(tmp_path):
    store = KnowledgeStore(tmp_path / "kb.db", tmp_path / "uploads")
    first = store.ingest_text(tenant_id="acme", owner_id="u1", title="A", text="同一份内容")
    second = store.ingest_text(tenant_id="acme", owner_id="u1", title="B", text="同一份内容")
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert len(store.list_documents("acme")) == 1

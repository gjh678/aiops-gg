from app.agent.skills import load_manifest


def test_skill_manifest_references_registered_tools():
    manifest = load_manifest()
    assert manifest["validation"]["ok"] is True
    assert manifest["validation"]["errors"] == []
    assert manifest["experts"]
    assert any(expert["id"] == "diagnosis" for expert in manifest["experts"])

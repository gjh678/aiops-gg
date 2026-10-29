"""离线评测 harness：只读 trace 与 case manifest，不连服务器、不调 LLM。"""

from .harness import evaluate_manifest, load_manifest, render_markdown, write_report

__all__ = ["evaluate_manifest", "load_manifest", "render_markdown", "write_report"]

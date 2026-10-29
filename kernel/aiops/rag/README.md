# kernel/aiops/rag

处置知识库的**本地混合检索 MVP**：Markdown 切块 → BM25 + 向量 → RRF → 简单 rerank → 引用。

## 模块

| 文件 | 职责 |
|---|---|
| `chunking.py` | 按 Markdown 标题/段落切块，保留 `doc_id/title/section/source_path` |
| `scoring.py` | 分词、纯 Python BM25、`EmbeddingProvider` 接口、hashing embedder、RRF、rerank |
| `retriever.py` | `HybridRetriever` 编排与带引用的人读输出 |

`KeywordOverlapReranker` 综合 RRF、标题/章节命中、正文词覆盖与动作意图：
查询含「处理/怎么/恢复/解决/处置」时，优先召回「执行情况、处置动作、恢复」章节，
审批/时间线等上下文章节的权重低于真正的执行结果。

## 工具接入

`kernel/aiops/tools/ops.py` 的 `search_knowledge(query, top_k)` 已把本模块封装为
只读工具（`Risk.READONLY`、`idempotent=True`），加入 `READ_ONLY_TOOLS`，
并通过 `kernel/mcp_servers/ops_server.py` 暴露为 MCP 工具；写操作仍不可见。

## 边界

- **完全离线**：不接 LLM、不联网。
- `HashingEmbedder` 只是确定性哈希向量，**仅供离线测试**，不是生产语义模型；
  生产向量后端通过实现 `EmbeddingProvider` 协议接入。
- 召回内容只作参考，不得直接当作事实写入诊断结论，必须标注来源。

## 用法

```bash
python kernel/rag_demo.py --query "上次 carts-db 怎么处理" --top-k 3
```

输出包含工单号、章节、BM25/向量/RRF 分数与来源路径。当前知识库只有
`ops/kb/T20260927-001.md`，该查询可召回它。

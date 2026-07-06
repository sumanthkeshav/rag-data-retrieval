# Company Data Query — RAG Chatbot in n8n

A chat-based RAG (retrieval-augmented generation) pipeline built entirely in [n8n](https://n8n.io), answering financial questions over a corpus of company filings and equity research reports (Adani Ports / APSEZ and Reliance Industries). Ingests documents from Google Drive, embeds and stores them in Supabase (pgvector), and serves answers through a DeepSeek-powered AI agent with tool-based retrieval.

The interesting part of this project isn't the initial build — it's the **eval-driven iteration** that followed: a RAGAS-scored test set was used to measure every architecture change, catch a regression a prompt rewrite introduced, and validate (with a dedicated ablation run) that a specific fix was actually responsible for the improvement rather than a side effect of something else.

## RAGAS metrics used throughout this README

Every table below scores four metrics ([RAGAS](https://docs.ragas.io), judge model gpt-4o-mini). Two score the *answer*, two score *retrieval* — that split is what let the ablation later isolate reranking's effect on retrieval from its effect on the final answer:

| Metric | What it scores | In one line |
|---|---|---|
| **Faithfulness** | The generated answer | Does every claim in the answer actually trace back to the retrieved context? (Catches hallucination.) |
| **Answer Relevancy** | The generated answer | Does the answer actually address the question asked — not whether it's *correct*, just whether it's on-topic. |
| **Context Precision** | The retrieval step | Of the chunks retrieved, how many were actually relevant? (Signal-to-noise of retrieval.) |
| **Context Recall** | The retrieval step | Did retrieval find the chunk(s) that actually contain the answer, at all? |

## Architecture

**Main workflow — ingestion + chat agent:**

![Company Data Query workflow — ingestion](screenshots/company-data-query-ingestion.png)

- **Ingestion** (above): a manual bulk-backfill path and a per-company Google Drive trigger both feed the same download → chunk → embed → insert pipeline into a shared Supabase `documents` table.

![Company Data Query workflow — chat agent](screenshots/company-data-query-agent.png)

- **Chat agent** (above): a chat trigger hands off to a DeepSeek v4-flash AI agent with buffer-window memory, which calls a retrieval tool and composes the final answer. The red block is the pre-rerank direct-retrieval tool, disconnected and kept only for rollback.

**Sub-workflow — retrieve + rerank tool:**

![RAG Retrieve+Rerank Tool workflow](screenshots/rag-retrieve-rerank-tool.png)

Called by the agent as a tool. Retrieves a wide candidate pool (top 20 by vector similarity), then uses a single LLM call to score all 20 for actual relevance and keeps the top 8 — a listwise LLM rerank, not a dedicated cross-encoder model, since that's what's available without new infra.

## Why reranking, and how I know it's actually responsible

The obvious question when you add a reranker on top of a widened candidate pool: is the improvement coming from the rerank step, or just from having more candidates to begin with? I ran a dedicated ablation to separate the two — same widened pool (topK 20), but skipping the LLM rerank and handing all 20 raw candidates to the agent unfiltered:

| Config | Faithfulness | Answer Relevancy | Context Precision | Context Recall |
|---|---|---|---|---|
| Baseline (topK 8, no rerank) | 0.744 | 0.651 | 0.510 | 0.750 |
| **Widen only** (topK 20, no rerank) | 0.808 | 0.681 | **0.460** | 0.756 |
| **Widen + rerank** (topK 20 → rerank → 8) | 0.843 | 0.752 | **0.795** | 0.812 |

Widening the pool *without* reranking actually made precision worse than the original setup — more unfiltered noise handed to the agent. The reranking step is what turns that wider pool into a real improvement (+0.285 precision, most of the answer-relevancy recovery). Full write-up in [`evals/RESULTS.md`](evals/RESULTS.md).

## Eval-driven iteration

Every architecture or prompt change was scored against the same 33-question test set:

| Version | Faithfulness | Answer Relevancy | Context Precision | Context Recall | Notes |
|---|---|---|---|---|---|
| Baseline | 0.826 | 0.803 | 0.548 | 0.800 | Post-fix starting point |
| Phase 1 — prompt rewrite | 0.738 | 0.654 | 0.477 | 0.806 | Reliability fixed, but introduced false refusals |
| Phase 1.1 — targeted fix | 0.744 | 0.651 | 0.510 | 0.750 | Flat — real bottleneck wasn't the prompt |
| **Phase 2 — retrieve + rerank** | **0.843** | **0.752** | **0.795** | **0.812** | Biggest single win — see ablation above |

Full history, root-cause analysis per phase, and what's still open: [`evals/IMPROVEMENT_PLAN.md`](evals/IMPROVEMENT_PLAN.md) and [`evals/RESULTS.md`](evals/RESULTS.md).

## A deliberate scope decision

Early on, cross-company comparison questions ("which company had higher revenue?") reliably failed — not because retrieval was bad, but because single-query retrieval structurally can't balance coverage across two entities. The fix that would address this properly is multi-query retrieval. I didn't build it. Instead, the product scope was narrowed: comparison questions are out of scope, and the agent now recognizes and declines them immediately (no wasted retrieval calls) rather than quietly failing after exhausting its retry budget. Sometimes the right fix is scoping the problem out, not engineering around it.

## Stack

- **Orchestration**: n8n (self-hosted)
- **LLM**: DeepSeek v4-flash (agent + reranker)
- **Embeddings**: OpenAI `text-embedding-ada-002`
- **Vector store**: Supabase (pgvector)
- **Ingestion source**: Google Drive
- **Eval harness**: Python + RAGAS, judged by gpt-4o-mini

## Repo contents

```
company-data-query.json          # main workflow export
rag-retrieve-rerank-tool.json    # retrieval sub-workflow export
evals/
  RESULTS.md                     # RAGAS scores per iteration, with analysis
  IMPROVEMENT_PLAN.md             # root-cause diagnosis + rationale per change
  test_set.json                   # 33-question eval set
  run_eval.py / run_eval_ablation.py
screenshots/
  company-data-query-ingestion.png
  company-data-query-agent.png
  rag-retrieve-rerank-tool.png
```

## Known limitations

- No ingestion dedup — re-running the manual backfill re-embeds everything.
- New company folders require manually adding a Drive trigger node (n8n's Drive trigger can't watch recursively).
- A handful of facts (e.g. one specific dividend figure) don't surface even with reranking — a chunk-boundary issue in ingestion, not a ranking issue. Fixing it means atomic-fact chunking, which requires re-embedding the whole corpus — deliberately deferred rather than done casually.

Full detail on all known issues: see the "Known Issues" section of the internal working notes in this repo.

#!/usr/bin/env python3
"""
RAGAS eval harness for the Company Data Query workflow.

For each question in test_set.json:
  1. POST to the n8n chat webhook, capture the agent's final answer.
  2. Fetch the resulting execution from n8n's API, extract the chunks
     retrieved by the Supabase Vector Store1 tool as "contexts".
  3. Assemble a RAGAS EvaluationDataset and score faithfulness,
     answer_relevancy, context_precision, context_recall.

Usage:
  .venv/bin/python run_eval.py [--limit N] [--out results.json]
"""
import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

HERE = Path(__file__).parent
load_dotenv(HERE / ".env", override=True)

N8N_BASE = "http://localhost:5678"
WEBHOOK_URL = f"{N8N_BASE}/webhook/c7d14f4c-837d-456c-aa71-d3531068b41b/chat"
WORKFLOW_ID = "p76Ay7xTNxDFjDIz"
# Phase 2: retrieval moved into a sub-workflow (Retrieve + Rerank Tool) called via
# Call n8n Sub-Workflow Tool, so contexts now live in a separate execution record.
RERANK_SUBWORKFLOW_ID = "RnPspnSIw2HGss6i"

MCP_JSON = Path("/Users/susmitha/Desktop/n8n-workflows/.mcp.json")
N8N_API_KEY = json.loads(MCP_JSON.read_text())["mcpServers"]["n8n-mcp"]["env"]["N8N_API_KEY"]


def ask_agent(question: str, session_id: str, timeout=120):
    resp = requests.post(
        WEBHOOK_URL,
        json={"chatInput": question, "sessionId": session_id},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json().get("output", "")


def latest_executions(workflow_id: str, limit: int = 5):
    r = requests.get(
        f"{N8N_BASE}/api/v1/executions",
        params={"workflowId": workflow_id, "limit": limit},
        headers={"X-N8N-API-KEY": N8N_API_KEY},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["data"]


def get_contexts(since_ts: float):
    """Phase 2+: retrieval runs inside the RAG Retrieve+Rerank Tool sub-workflow
    (a separate execution record per tool call), not in the main workflow's
    execution. Pull every sub-workflow execution started at/after since_ts
    (covers the agent calling the tool more than once per question) and
    concatenate the top-8 reranked contexts each one produced."""
    from datetime import datetime, timezone

    contexts = []
    for e in latest_executions(RERANK_SUBWORKFLOW_ID, limit=5):
        started = e.get("startedAt")
        if started:
            try:
                started_epoch = datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp()
            except ValueError:
                started_epoch = None
        else:
            started_epoch = None
        if started_epoch is not None and started_epoch < since_ts - 5:
            continue

        detail = requests.get(
            f"{N8N_BASE}/api/v1/executions/{e['id']}",
            params={"includeData": "true"},
            headers={"X-N8N-API-KEY": N8N_API_KEY},
            timeout=30,
        )
        detail.raise_for_status()
        run_data = detail.json()["data"]["resultData"]["runData"]
        for run in run_data.get("Parse & Select Top 8", []):
            items = run.get("data", {}).get("main", [[]])[0]
            for item in items:
                contexts.extend(item.get("json", {}).get("contexts", []))
    return contexts


def run_harness(questions, delay=1.0):
    results = []
    for i, q in enumerate(questions, 1):
        print(f"[{i}/{len(questions)}] {q['id']}: {q['question'][:70]}...", flush=True)
        session_id = f"ragas-{q['id']}-{uuid.uuid4().hex[:8]}"
        t0 = time.time()
        try:
            answer = ask_agent(q["question"], session_id)
        except Exception as e:
            print(f"  ERROR asking agent: {e}", flush=True)
            answer = ""
        elapsed = time.time() - t0

        contexts = []
        try:
            contexts = get_contexts(t0)
        except Exception as e:
            print(f"  ERROR fetching contexts: {e}", flush=True)

        print(f"  -> {elapsed:.1f}s, {len(contexts)} contexts, answer[:80]={answer[:80]!r}", flush=True)
        results.append({
            "id": q["id"],
            "question": q["question"],
            "ground_truth": q["ground_truth"],
            "answer": answer,
            "contexts": contexts,
            "elapsed_sec": round(elapsed, 1),
            "category": q.get("category"),
            "contributor": q.get("contributor"),
        })
        time.sleep(delay)
    return results


def score_with_ragas(results):
    import warnings
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings
    from ragas import evaluate, EvaluationDataset, SingleTurnSample
    from ragas.llms import LangchainLLMWrapper
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.metrics import (
        Faithfulness,
        AnswerRelevancy,
        ContextPrecision,
        ContextRecall,
    )

    judge_llm = LangchainLLMWrapper(ChatOpenAI(model="gpt-4o-mini", api_key=os.environ["OPENAI_API_KEY"]))
    judge_embeddings = LangchainEmbeddingsWrapper(
        OpenAIEmbeddings(model="text-embedding-3-small", api_key=os.environ["OPENAI_API_KEY"])
    )

    samples = []
    for r in results:
        if not r["answer"] or not r["contexts"]:
            continue  # unscoreable — no answer or no retrieved context
        samples.append(SingleTurnSample(
            user_input=r["question"],
            response=r["answer"],
            retrieved_contexts=r["contexts"],
            reference=r["ground_truth"],
        ))

    if not samples:
        print("No scoreable samples (all answers/contexts empty).")
        return None

    dataset = EvaluationDataset(samples=samples)
    metrics = [
        Faithfulness(llm=judge_llm),
        AnswerRelevancy(llm=judge_llm, embeddings=judge_embeddings),
        ContextPrecision(llm=judge_llm),
        ContextRecall(llm=judge_llm),
    ]
    return evaluate(dataset=dataset, metrics=metrics)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None, help="only run first N questions")
    ap.add_argument("--out", default=str(HERE / "2026-07-03_baseline.json"))
    ap.add_argument("--raw-only", action="store_true", help="skip RAGAS scoring, just collect answers/contexts")
    args = ap.parse_args()

    test_set = json.loads((HERE / "test_set.json").read_text())
    questions = test_set["questions"]
    if args.limit:
        questions = questions[: args.limit]

    print(f"Running {len(questions)} questions against {WEBHOOK_URL}\n", flush=True)
    results = run_harness(questions)

    raw_out = HERE / f"raw_{Path(args.out).stem}.json"
    raw_out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"\nRaw answers/contexts saved to {raw_out}")

    failed = [r for r in results if not r["answer"]]
    no_context = [r for r in results if not r["contexts"]]
    print(f"\n{len(results)} total, {len(failed)} failed to answer, {len(no_context)} had no retrieved context")

    if args.raw_only:
        return

    print("\nScoring with RAGAS (gpt-4o-mini judge)...")
    scores = score_with_ragas(results)
    if scores is None:
        return

    df = scores.to_pandas()
    summary = {
        "run_date": "2026-07-04",
        "n_questions": len(results),
        "n_failed_to_answer": len(failed),
        "n_no_context": len(no_context),
        "mean_scores": {
            col: float(df[col].mean())
            for col in df.columns
            if col in ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
        },
        "per_question": df.to_dict(orient="records"),
    }
    Path(args.out).write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    print(f"\nRAGAS results saved to {args.out}")
    print(json.dumps(summary["mean_scores"], indent=2))


if __name__ == "__main__":
    main()

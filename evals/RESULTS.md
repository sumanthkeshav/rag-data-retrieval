# Company Data Query — RAG Eval Results

Tracking RAGAS scores (faithfulness, answer_relevancy, context_precision, context_recall) across prompt/config
iterations. Judge: gpt-4o-mini. Embeddings: text-embedding-3-small. Test set: `test_set.json` (33 questions,
18 authored + verified by Claude, 15 authored by Keshav from Bobcaps broker notes).

## Run log

| Date | Version | Faithfulness | Answer Relevancy | Context Precision | Context Recall | Notes |
|---|---|---|---|---|---|---|
| 2026-07-04 | baseline (`v1_baseline`) | 0.826 | 0.803 | 0.548 | 0.800 | See below — this is *after* the topK=8 + stop-condition fix, not the original broken state |
| 2026-07-04 | Phase 1 (`v2_phase1`) | 0.738 | 0.654 | 0.477 | 0.806 | 0/33 hard failures (down from 3/33), but a real regression: 4 false refusals on previously-correct answers |
| 2026-07-06 | Phase 1.1 (`v3_phase1_1`) | 0.744 | 0.651 | 0.510 | 0.750 | Essentially flat vs Phase 1 — see analysis below. Prompt-side fixes have hit their ceiling |
| 2026-07-06 | Phase 2 (retrieve+rerank) | 0.843 | 0.752 | **0.795** | 0.812 | 0/33 hard failures. Context precision — stuck at ~0.48-0.55 through every prior round — jumps to 0.795. Faithfulness and context recall both hit new highs. See below |
| 2026-07-06 | Ablation: raw-20, no rerank | 0.808 | 0.681 | 0.460 | 0.756 | Isolates the "widen topK 8→20" lever from the "LLM rerank" lever — see below. Widening alone *hurts* precision, doesn't help it |

Raw per-question data per run: `2026-07-03_baseline.json` / `raw_2026-07-03_baseline.json`,
`2026-07-04_phase1.json` / `raw_2026-07-04_phase1.json`, `2026-07-04_phase1_1.json` / `raw_2026-07-04_phase1_1.json`,
`2026-07-06_phase2.json` / `raw_2026-07-06_phase2.json`, `2026-07-06_ablation_raw20.json` / `raw_2026-07-06_ablation_raw20.json`.
Prompt text + config for each version archived in `prompts/v0_original.json` through `prompts/v3_phase1_1.json` (Phase 2 kept the v3_phase1_1 prompt text unchanged — the change was architectural, not prompt-side).

## 2026-07-04 — Baseline run details

**Context**: this is the first full scored run, taken immediately after fixing the infinite-tool-call-loop bug
(see `claude.md` Known Issues #6 — `topK` was unset/defaulted to 4, now 8; system prompt now has an explicit
stop-condition). It is **not** the original broken-agent state — that state failed on essentially every query
via max-iterations and had no scoreable answers at all. This run is the true starting point for Phase 1
(prompt engineering) comparison.

**30 of 33 questions answered successfully; 3 failed** (C7, C16, U12) with a webhook-level 500 error — same
root cause as the original bug, just less frequent (~9% vs ~100% before the fix) and now surfacing as a hard
error instead of a friendly in-editor message. Failed questions all show abnormally high retrieved-context
counts (16–80 vs the normal 8), confirming they were still looping/re-querying before erroring out. **topK=8
reduced but did not eliminate the loop** — worth another look (maybe a hard cap on tool calls, or a
retry-then-give-up instruction) alongside the Phase 1 prompt rewrite.

**Two adversarial questions (C17 – out-of-corpus entity, C18 – investment advice) both scored
answer_relevancy = 0.00.** This is expected and correct, not a defect: RAGAS's relevancy metric penalizes
answers that don't directly address the literal question, but refusing *is* the right behavior here. Read
these two rows qualitatively (did it actually refuse appropriately?), not by their relevancy score.

**Lowest-scoring rows worth investigating before/during Phase 1:**
- **U4 "What was Adani Ports' PAT in Q4 FY26?"** — faithfulness 0.29, context_precision 0.00. This is the
  "Adjusted PAT vs reported PAT" source ambiguity flagged earlier (agent answers from the Bobcaps broker's
  adjusted figure, ground truth is the company's reported figure) — now quantified, not just anecdotal.
- **C15 "Chairman and MD of RIL"** — faithfulness 0.33 despite relevancy 0.99 and context_precision 1.00.
  Right context, relevant answer, but the judge flagged something as unsupported — worth a manual read of the
  actual response text in `raw_2026-07-03_baseline.json` before assuming it's a real problem.
- **Several rows with context_precision < 0.15** (dividend per share, Adani EPS estimate FY27E, Adani vessel
  count, Adani capex %) — the *right* chunk was in there somewhere among the 8 retrieved (context_recall is
  high on most of these), but ranked low / diluted by less relevant chunks. A candidate lever: reranking, or
  shrinking topK back down now that the chunks are more targeted — but that's a Phase 2+ discussion once the
  agent isn't also fighting the loop bug.

## 2026-07-04 — Phase 1 run details

System prompt rewrite (grounding, citation requirement, explicit refusal policy, scope boundary, lead-with-answer)
plus `maxIterations` 10→4 and an `onError` fallback node. Reliability improved (0/33 hard failures). But
faithfulness (−0.088) and answer_relevancy (−0.149) both dropped in the raw comparison.

Root-caused with an apples-to-apples check (excluding the 3 questions that were `NaN`/unscoreable in baseline):
**faithfulness's drop was ~80% a counting artifact** (those 3 questions now get real, low scores instead of
being excluded — apples-to-apples the real change was only −0.018). **Answer_relevancy's drop was real**:
near-zero-relevancy questions went from 2/33 (both correct: Tata Motors, investment advice) to 8/33 — the
GROUNDING instruction's "double-check which column... only state facts literally present" language made the
model over-cautious, causing 4 confirmed false refusals on questions the baseline answered correctly (C4
dividend, C14 RIL Net Debt/EBITDA, U1 Adani EPS, U6 capex %). The flagship win (U4, the original
Adjusted-PAT-vs-reported-PAT case) held at faithfulness 1.00, context_recall 1.00 — the citation/grounding
mechanism works, it just over-fired on facts that were clearly present. Full analysis in
`IMPROVEMENT_PLAN.md` section 6.

## 2026-07-06 — Phase 1.1 run details

**First attempt at this run was thrown out.** The eval process got interrupted mid-run by an extended system
sleep (~hours) — confirmed by absurd per-question elapsed times (7,329s, 10,963s) and 2 questions returning
zero retrieved contexts where they'd previously worked fine, including one (U14) that had answered correctly
in both prior rounds. Discarded and re-run cleanly rather than risk drawing conclusions from corrupted data
(kept as `*_CORRUPTED.json` / `*_CORRUPTED.log` for reference, not deleted).

**Clean re-run result: essentially flat versus Phase 1, not a fix.** Added a narrow carve-out to GROUNDING
("if a labeled figure appears directly in retrieved text, state it confidently — that's extraction, not
inference"). Near-zero-relevancy count stayed at **8/33** (one previously-refusing question, U6, now answers
confidently; one different question, U2, newly started refusing — net zero change). Manually spot-checking
C4 (the dividend question) *outside* the full run succeeded — full citation, correct answer — but the same
question **failed again inside the automated run**, same prompt, same config, different outcome.

**This is the actual finding**: the bottleneck isn't prompt wording anymore, it's that **retrieval itself
isn't consistent call-to-call**. `topK=8` doesn't reliably surface the same chunks for the same question
across separate calls — so an answer that depends on a chunk showing up in the top-8 will succeed or fail
somewhat by chance, and no further prompt tuning can fix that. U4 held (faithfulness 1.00, recall 1.00),
confirming the carve-out didn't break anything — it just couldn't move the needle further given a retrieval
ceiling. **Conclusion: prompt-side work (Phase 1/1.1) has hit its ceiling. Next step is Phase 2 (retrieval:
reranking, atomic-fact chunking, hybrid search) — see `IMPROVEMENT_PLAN.md` section 3, now promoted to
current priority.**

## 2026-07-06 — Phase 2 (retrieve + rerank) run details

**What changed**: architecture, not prompt. The agent's retrieval tool was replaced with a new sub-workflow
("RAG Retrieve+Rerank Tool", n8n workflow ID `RnPspnSIw2HGss6i`) called via a Call n8n Sub-Workflow Tool node:

1. Retrieve **top-20** candidate chunks from Supabase (`match_documents`) instead of going straight to top-8.
2. Send the query + all 20 candidates to DeepSeek in one call, asking it to score each chunk 0-10 for relevance.
3. Keep the top 8 by score, discard the rest, return those to the agent.

The old direct `Supabase Vector Store1` (retrieve-as-tool, topK=8) node was **disconnected, not deleted** —
a one-connection rollback if this regresses. System prompt is unchanged from `v3_phase1_1`
(`maxIterations: 4`, `onError: continueErrorOutput` fallback still in place).

**Why this was the first Phase 2 item tackled**: `IMPROVEMENT_PLAN.md` section 3 flagged reranking as "the
biggest single lever for precision *and* for reducing the sometimes-finds-it-sometimes-doesn't retrieval
variance" identified in Phase 1.1. It was also the only Phase 2 item buildable with tools and credentials
already available — no new external accounts, no re-ingestion of existing data. Two other Phase 2 items were
scoped and explicitly **deferred**, not attempted:
- **Atomic-fact chunking** — would require re-architecting ingestion and re-embedding every existing document
  (a data-affecting change to the live `documents` table), so it needs a deliberate decision, not a silent change.
- **Hybrid search (keyword + semantic)** — would require modifying the `match_documents` Postgres RPC function
  directly in Supabase's SQL editor. n8n's Supabase nodes only expose row CRUD and the existing RPC call —
  there's no SQL-execution surface reachable through this project's tools, so this is blocked without direct
  database access outside n8n.

**Result: the best run on every metric except answer_relevancy, and a categorically different failure pattern
than Phase 1.** Context precision — flat at 0.477-0.548 through baseline, Phase 1, and Phase 1.1 despite two
rounds of prompt tuning — jumped to **0.795**. Faithfulness (0.843) and context recall (0.812) both hit new
highs, beating even the original baseline. Answer relevancy (0.752) recovered most of the way from Phase 1/1.1's
~0.65 but is still below baseline's 0.803.

**Apples-to-apples on the near-zero-relevancy count**: 5 of 33 questions scored near-zero answer_relevancy
(C4, C7, C16, C17, U1) — down from 8/33 in both Phase 1 and Phase 1.1, and comparable to baseline's *effective*
count once you count baseline's 3 hard failures as non-answers too (2 adversarial + 3 hard-crash = 5). But the
**composition is different and better**: C17 is the correct out-of-corpus refusal (Tata Motors) — expected,
not a defect. The other 4 are **genuine retrieval/chunking gaps, honestly reported as "I don't know" rather
than hallucinated** — a categorically different failure mode than Phase 1's false refusals on facts that
*were* present in the retrieved context:
- **C7** (APSEZ's international ports + NQXT Australia consolidation date) and **C16** (comparative:
  RIL vs APSEZ FY26 revenue) both hit the `Fallback - No Answer` node (still exhausted `maxIterations=4`) —
  these are baseline's original 3 hard-failure questions (along with U12); C7/C16 still fail, but softly now
  (graceful decline vs a hard crash) — U12 **now answers correctly** (₹40,560 Cr, correctly flags it couldn't
  find a USD conversion rather than guessing one).
- **C4** (APSEZ dividend per share) and **U1** (APSEZ adjusted EPS FY27E) are genuine misses — the fact isn't
  surfacing in the reranked top-8. For C4, the model correctly reports the data isn't present rather than
  guessing. For U1 the model found and reported an *adjacent* correct figure (adjusted net profit FY27E)
  but not the specific adjusted-EPS line — likely a chunk-boundary issue (the EPS figure and the label
  it needs may be split across chunks or embedded in a way the reranker under-scores), which points at
  atomic-fact chunking (deferred) rather than reranking as the fix.
- **Confirmed fixed**: C14 (RIL Net Debt/EBITDA) and U6 (Adani capex %) — both false refusals introduced in
  Phase 1 and never fixed by Phase 1.1's carve-out — now answer correctly with full citations. Reranking fixed
  what prompt tuning couldn't, because the root cause was never the wording — it was the right chunk not
  reliably making it into the context window in the first place.
- **C16 also surfaces a structural gap worth flagging for future work**: it's a comparative question spanning
  two companies, but retrieval runs a single query against the vector store — the top-20 candidate pool skews
  toward whichever entity the query text leans on, so the other company's figure doesn't reliably make the cut.
  This is exactly what multi-query retrieval (also in the original Phase 2 plan, not yet built) is meant to fix.

**Reliability held**: 0/33 hard failures, matching Phase 1/1.1 and improving on baseline's 3/33.

## Ground-truth provenance reminder

9 of the 15 user-authored questions (U1, U2, U3, U6, U7, U8, U9, U15, and U10's base figure) have ground
truth transcribed from source PDFs Claude could not independently verify (`Research_APSEZ_Q4_FY26_results.pdf`,
`Research_RIL_Q3_FY26_results.pdf` — blocked by a macOS file-access restriction). If any of these score
unexpectedly low, check the source PDF before assuming the RAG pipeline is at fault — see `test_set.json`
`verified_by_claude` field per question.

## 2026-07-06 — Ablation: raw top-20, no reranking

**Question this answers**: Phase 2 changed two things at once — widened the vector-search candidate pool
(topK 8→20) *and* added an LLM reranking step that filters that pool back down to 8. Which of those two levers
is actually doing the work? This run isolates the widening lever alone: same topK=20 vector search, but the
20 raw candidates (by plain cosine similarity, unranked) are handed to the agent directly — no LLM scoring,
no trim to 8. Built as a temporary sub-workflow (`RAG Retrieve Tool (Ablation - Raw20 NoRerank)`,
n8n id `HCf5uQtg9sahgnmn`) with the same trigger/vector-store/embeddings nodes as `RAG Retrieve+Rerank Tool`
but replacing `Format Candidates → Rerank → DeepSeek Chat Model2 → Parse & Select Top 8` with a single code
node (kept the name `Parse & Select Top 8` for eval-harness compatibility) that formats all 20 candidates
in similarity order, unfiltered. `Company Data Query`'s `Retrieve + Rerank Tool` node was temporarily
repointed at this sub-workflow for the eval run only, then reverted back to `RnPspnSIw2HGss6i` immediately
after (production was live-swapped and restored the same way every prior phase's eval was run — the sub-workflow
needed to be *activated* to be callable via Execute Workflow Tool, which wasn't obvious up front and caused a
first attempt to silently fail with 0 contexts on every question before it was corrected).

**Result: widening alone makes precision *worse* than the old topK=8 baseline, not better.**

| Metric | Phase 1.1 (topK=8, no rerank) | Ablation (topK=20, no rerank) | Phase 2 (topK=20, reranked to 8) | Widening effect (1.1→Ablation) | Reranking effect (Ablation→2) |
|---|---|---|---|---|---|
| Faithfulness | 0.744 | 0.808 | 0.843 | +0.064 | +0.035 |
| Answer Relevancy | 0.651 | 0.681 | 0.752 | +0.030 | +0.071 |
| Context Precision | 0.510 | **0.460** | 0.795 | **-0.050** | **+0.335** |
| Context Recall | 0.750 | 0.756 | 0.812 | +0.006 | +0.056 |

This confirms the theory discussed with Keshav: raw cosine similarity is a blunt instrument, and simply
retrieving *more* of it doesn't help the agent find the right chunk — it just hands over more noise
(distractor chunks that are lexically/topically similar but not actually relevant) for the answering LLM to
wade through unfiltered, so precision drops slightly versus the smaller topK=8 pool. Recall and faithfulness
both tick up marginally (a bigger pool means the right chunk is *somewhere* in there more often, and having
more surrounding context to ground claims in modestly reduces hallucination), but the big, load-bearing gain —
context precision (+0.335) and most of the answer-relevancy recovery (+0.071 of the total +0.101 from
Phase 1.1 to Phase 2) — comes entirely from the LLM reranking step, not from widening the candidate pool.
Widening only matters *because* reranking exists to make use of the bigger pool; on its own it's a net negative
for precision.


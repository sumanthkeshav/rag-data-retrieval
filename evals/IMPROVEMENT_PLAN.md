# Company Data Query — RAG Improvement Plan

Bridges the baseline eval (`2026-07-03_baseline.json` / `RESULTS.md`) and the next round of changes. Read this
before touching the system prompt or the ingestion pipeline — it's the "why" behind what we're about to build.

---

## 1. Baseline recap (2026-07-04 run)

| Metric | Score | Verdict |
|---|---|---|
| Faithfulness | 0.826 | Good on average, but a few bad outliers (dense tables cause misattribution) |
| Answer Relevancy | 0.803 | Good — the 2 lowest scores are *correct refusals*, not defects |
| Context Precision | 0.548 | **Weakest metric** — right chunk often present but buried under noise |
| Context Recall | 0.800 | Good on average, but 0.00 on rows where retrieval never found the right *document* |
| Reliability | 30/33 answered | 3/33 (~9%) still hit the max-iteration tool-call loop despite the topK=4→8 fix |

30 questions scored; 3 failed outright (webhook 500, same root cause as the original loop bug, just less frequent).

---

## 2. Root cause per problem (grounded in actual eval rows, not guesses)

### 2a. Context Precision (0.548) — retrieval ranking is noisy
**Example**: C4 (dividend per share) — faithfulness 1.00, recall 1.00, but precision 0.12. The right chunk *was*
retrieved, but chunks 1–2 were a table of contents and unrelated capex guidance. The model got the right answer
despite the ranking, not because of it.
**Root cause**: pure vector similarity search with no reranking step and no keyword/exact-term signal.

### 2b. Faithfulness outliers — dense multi-quarter tables get misattributed
**Example**: U4 (Adani Ports PAT Q4 FY26) — faithfulness 0.29. Retrieved chunks are raw table blobs
(`Q4FY26 Q4FY25 YoY Q3FY26 QoQ FY26 FY25...`) with many columns. The model has to correctly map which number
belongs to which quarter/label when synthesizing prose, and it sometimes doesn't.
**Root cause**: chunking preserves whole tables as unstructured text instead of normalizing them into
unambiguous atomic facts before embedding.

### 2c. Context Recall failures — retrieval sometimes never finds the right *document*
**Example**: U4 again — recall 0.00. 16 chunks retrieved across retries, all from the Bobcaps broker note,
none from APSEZ's own official results deck (which has the ground-truth "₹3,308 Cr reported PAT" figure).
**Root cause**: query phrasing ("PAT", "profit after tax") semantically favors whichever document uses similar
wording — a lexical/semantic mismatch problem, not a ranking problem. More retries with the same embedding
strategy don't fix this; a structurally different document just never surfaces.

### 2d. Answer Relevancy outliers — expected, not a defect
**Example**: C17 (Tata Motors, out-of-corpus) and C18 (investment advice) both scored 0.00. Both are *correct
refusals*. The metric penalizes any answer that doesn't reverse-engineer into something resembling the original
question — a refusal never will, regardless of how correct it is. Track these separately going forward; don't
average them in with genuinely-answerable questions when judging "improvement."

### 2e. Reliability — residual max-iteration loop (~9%)
Not a RAGAS metric, but a hard failure mode. The topK 4→8 fix (2026-07-04) reduced this from ~100% to ~9%, but
didn't eliminate it — the agent still occasionally reformulates and retries past all 10 iterations without
ever giving up cleanly.

---

## 3. Action plan

### Phase 1 — System prompt rewrite (do this first)
Targets: faithfulness, answer relevancy, reliability. Cheap, fast, no data re-ingestion needed — the reason to
do this before Phase 2 is to keep the before/after comparison clean (change one variable, re-measure, then
move to the next).

1. **Grounding rule** — state only facts literally present in retrieved context; no cross-chunk inference or
   combining numbers across quarters/columns unless the connection is explicit in the text.
2. **Citation requirement** — cite which retrieved chunk/document each claim comes from. Forces the model to
   point at source text, which makes it harder to slip in an unsupported claim.
3. **Explicit refusal policy** — formalize what already happens correctly for out-of-corpus entities (e.g.
   Tata Motors): if the retrieved context doesn't contain the answer, say so plainly instead of guessing.
4. **Explicit scope boundary** — formalize the investment-advice refusal (already correct behavior for C18;
   make it a named rule so it's not accidental).
5. **Lead with the answer** — direct answer first, elaboration after. Should nudge answer_relevancy up on the
   genuinely-answerable questions.
6. **Tighter stop condition** — the existing "stop after tool returns relevant results" instruction reduced
   but didn't eliminate the loop. Strengthen to something like: "if two tool calls in a row don't surface the
   needed fact, say you don't have enough information and stop — do not keep retrying with reworded queries."
   Consider also lowering `maxIterations` (e.g. 10 → 5) so a genuine failure surfaces faster and cheaper.

### Phase 2 — Retrieval & chunking (do this after Phase 1 is measured)
Targets: context precision, context recall. Bigger lift — touches ingestion, not just the agent.

1. **Reranking pass** — add a second-stage relevance scorer after initial vector retrieval, before handing
   chunks to the agent. Biggest single lever for precision.
2. **Atomic-fact chunking for tables** — instead of embedding raw multi-quarter tables as one blob, normalize
   them into discrete statements at ingestion time (e.g. "Adani Ports Q4 FY26 PAT: ₹3,308 Cr, +9% YoY"). Helps
   faithfulness *and* precision/recall simultaneously, since retrieval is matching against unambiguous text.
3. **Hybrid search (keyword + semantic)** — catches exact-term queries (e.g. "PAT") that pure embedding
   similarity can miss when a document phrases things slightly differently.
4. **Multi-query retrieval** — reformulate the question 2-3 ways and union the results, instead of betting
   everything on one embedding of the literal question. Directly targets "always retrieves the wrong document."
5. **Revisit topK** — once reranking and better chunking are in place, topK may be safe to lower back down
   (less noise per call, cheaper, faster) — retest rather than assume.

---

## 4. Sequencing rationale

Prompt changes (Phase 1) are reversible, fast to test, and don't touch the ~9 ingested documents. Retrieval
changes (Phase 2) require re-chunking/re-embedding and are a bigger commitment. Doing Phase 1 first and
re-running the full eval isolates its effect before Phase 2 changes are layered on — otherwise we won't know
which change caused which score movement.

## 5. Success criteria for the Phase 1 re-run

- Faithfulness mean rises meaningfully (target: >0.90) — fewer misattributed table values.
- Answer relevancy mean rises **on non-adversarial questions** (track C17/C18 separately, don't expect or want
  their score to rise).
- Max-iteration failure rate drops from 3/33 toward 0/33.
- Context precision/recall are **expected to stay roughly flat** — Phase 1 doesn't touch retrieval. If they
  move a lot, that's a signal something unexpected happened (or the prompt change indirectly affected the
  agent's retrieval query phrasing) and is worth a second look before starting Phase 2.

---

## 6. Phase 1 result (2026-07-04) — mixed, root-caused precisely

Phase 1 was built and run (`2026-07-04_phase1.json` / `raw_2026-07-04_phase1.json`). Reliability improved
(0/33 hard failures, down from 3/33 — the `onError` fallback works). But faithfulness and answer_relevancy
both *dropped* in the raw comparison. Digging in with an apples-to-apples analysis (excluding the 3 questions
that were unscoreable `NaN` in baseline and are now real-but-low scores) isolated exactly what happened:

| Metric | Raw delta | Apples-to-apples delta | Verdict |
|---|---|---|---|
| Faithfulness | −0.088 | **−0.018** | Mostly a counting artifact (see below), not a real regression |
| Answer Relevancy | −0.149 | **−0.081** | Real regression — see cause below |
| Context Precision | −0.071 | n/a | Not caused by the prompt (doesn't depend on the answer) — likely retrieval-call variance between runs |
| Context Recall | +0.006 | n/a | Flat, as expected — Phase 1 doesn't touch retrieval |

**Why faithfulness looked worse but mostly isn't**: the 3 originally-hard-failed questions (C7, C16, U12) went
from `NaN` (excluded from the average) to real, low scores (0.00, 0.17, 0.00) once the fallback started
answering them instead of crashing. Those 3 numbers alone explain ~80% of the reported faithfulness drop —
they were always this bad, they just weren't counted before.

**Why answer_relevancy really did drop — the actual bug in Phase 1**: the GROUNDING section's "double-check
which column it belongs to... only state facts literally present" instruction made the model **over-cautious**.
Refusal rate (questions scoring near-zero answer_relevancy) went from **2/33** (both correct: Tata Motors,
investment advice) to **8/33** (same 2 correct ones + 6 new false refusals). Confirmed by reading the raw
answers — these 4 are unambiguous regressions where baseline answered correctly and Phase 1 now declines:

| Question | Ground truth | Baseline | Phase 1 |
|---|---|---|---|
| C4 — APSEZ dividend | ₹7.5/share | ✅ correct | ❌ "neither document contains information about a dividend" |
| C14 — RIL Net Debt/EBITDA | 0.60x | ✅ correct | ❌ full refusal |
| U1 — Adani EPS | ₹55.5 | ✅ correct | ❌ "I do NOT have an explicit adjusted EPS" |
| U6 — capex % | 60-70% | ✅ correct | ❌ "unable to answer with confidence" |

**The flagship win held**: U4 (the original "Adjusted PAT vs reported PAT" case, faithfulness 0.29 in baseline)
jumped to faithfulness 1.00, context_recall 1.00. The citation/grounding approach works — it just needs to stop
over-firing on facts that are clearly present.

**Methodological lesson for future rounds**: don't trust single-run score deltas under ~0.10 without reading
the actual answers. Two of the biggest apparent "regressions" (U10, C6) turned out to be RAGAS judge noise on
answers that were *more* correct than baseline, not real quality drops. The 4 false-refusal cases above are the
only ones confirmed by reading raw text, not inferred from scores alone.

## 7. Phase 1.1 — targeted fix (do this next, small and narrow)

Don't rewrite the whole prompt again — the citation/grounding mechanism works, it just needs one carve-out.
Add explicit permission to state clearly-present facts confidently, distinguishing "extraction" from the
"inference" the instruction is actually trying to prevent:

- Add to GROUNDING: *"If a labeled figure or fact appears directly in the retrieved text (a named row in a
  table, a number in a labeled sentence), state it confidently and cite the source — reading a clearly labeled
  value is not the kind of inference this rule is about. Only decline when the specific fact is genuinely
  absent from what was retrieved, not because it required reading a table to find it."*
- Reframe the "double-check which column" line from a doubt-inducing instruction to a positive action step:
  *"When reading a number from a multi-column financial table, identify the column matching the requested
  period, then state that number confidently"* (same accuracy goal, less hedging-inducing framing).
- Leave everything else (retrieval discipline, refusal policy for genuinely out-of-corpus questions, scope
  boundary, maxIterations=4, onError fallback) unchanged — those aren't implicated in this regression.

### Success criteria for Phase 1.1 — **not met**
- Near-zero-relevancy question count should drop from 8 back toward 2. **Actual: stayed at 8** (U6 fixed, U2
  newly broke — net zero).
- C4, C14, U1, U6 specifically should return to correct, confident answers. **Actual: only U6 did, and even
  that's a confident wrong number (75.3% vs ground truth 60-70%).** C4 succeeded in an isolated manual test but
  failed again inside the full automated run — same prompt, same question, different outcome.
- U4 should stay at ~1.00 faithfulness. **Met** — held at faithfulness 1.00, context_recall 1.00.

## 8. Phase 1.1 result (2026-07-06) — flat, and it reveals the real bottleneck

Applied the carve-out from section 7. First run attempt was corrupted by a multi-hour system sleep mid-eval
(confirmed via absurd elapsed times and 2 previously-working questions returning zero retrieved contexts) —
discarded, re-run cleanly. Clean result:

| Metric | Phase 1 | Phase 1.1 | Δ |
|---|---|---|---|
| Faithfulness | 0.738 | 0.744 | +0.006 (noise) |
| Answer Relevancy | 0.654 | 0.651 | −0.003 (flat) |
| Context Precision | 0.477 | 0.510 | +0.033 |
| Context Recall | 0.806 | 0.750 | −0.056 |

Essentially flat. **The important finding isn't the scores — it's why C4 behaved inconsistently.** The exact
same question, exact same prompt/config, succeeded when tested manually in isolation but failed inside the
full automated eval run. That's not explainable by prompt wording — it means **retrieval itself returns
different chunks for the same query on different calls.** `topK=8` grabs whichever 8 chunks are nearest by
embedding similarity at that moment; if the dividend chunk is chunk #9 on one call and #7 on another (due to
whatever non-determinism exists in the vector search path), the answer flips between correct and refused with
no prompt change involved.

**Conclusion: prompt-side iteration (Phase 1, Phase 1.1) has hit its ceiling.** It fixed reliability (0/33 hard
failures, down from 3/33) and proved the citation/grounding mechanism works when the right chunk is actually
retrieved (U4 holds at 1.00 faithfulness across both rounds). But it cannot fix an answer that depends on
retrieval variance — no wording change makes a chunk retrieval more consistent. **Do not attempt a Phase 1.2
prompt tweak.** The evidence from two rounds now points at retrieval, not prompting, as the next lever.

## 9. Next step — Phase 2 (retrieval), promoted to current priority

Move to Phase 2 (section 3) now: reranking (biggest lever for precision *and* for reducing the "sometimes
finds it, sometimes doesn't" variance), atomic-fact chunking for the dense tables, hybrid search, multi-query
retrieval. Re-run `run_eval.py` afterward and save as `<date>_phase2.json` / `raw_<date>_phase2.json`, following
the same naming convention, and append the row to `RESULTS.md`.

## 10. Phase 2 result (2026-07-06) — reranking shipped, biggest single win of the project

Of the 5 Phase 2 items in section 3, only **reranking** (#1) was built and measured this round. The other four
were scoped and explicitly deferred rather than silently skipped:

- **Atomic-fact chunking (#2)** — needs re-architecting ingestion and re-embedding every existing document
  (destructive to the live `documents` table). Needs a deliberate decision before touching, not a default.
- **Hybrid search (#3)** — needs a SQL-level change to the `match_documents` Postgres RPC function in Supabase.
  n8n's Supabase nodes (row CRUD + the existing RPC call) don't expose raw SQL execution — blocked without
  direct database access outside n8n's toolset.
- **Multi-query retrieval (#4)** — not built this round. C16 (see below) shows exactly the failure mode it
  would fix (a comparative question spanning two companies loses to single-query retrieval bias) — good
  candidate for the next round.
- **Revisit topK (#5)** — moot in its original form (the old topK=8 node is disconnected, not deleted); the new
  architecture's equivalent knob is topK=20 candidates → rerank → top 8, chosen without tuning. Worth revisiting
  once multi-query or chunking changes land.

**What was built**: a new sub-workflow ("RAG Retrieve+Rerank Tool", id `RnPspnSIw2HGss6i`) that retrieves the
top 20 candidates from Supabase, sends all 20 + the query to DeepSeek in one call to score 0-10 for relevance,
keeps the top 8 by score. Wired in as the agent's tool via a Call n8n Sub-Workflow Tool node, replacing the old
direct `Supabase Vector Store1` retrieve-as-tool node (disconnected, not deleted — one-connection rollback).
System prompt unchanged from `v3_phase1_1`.

**Result**:

| Metric | Phase 1.1 | Phase 2 | Δ |
|---|---|---|---|
| Faithfulness | 0.744 | 0.843 | **+0.099**, new high (beats even baseline's 0.826) |
| Answer Relevancy | 0.651 | 0.752 | +0.101, still below baseline's 0.803 |
| Context Precision | 0.510 | **0.795** | **+0.285** — the metric stuck since baseline, unstuck |
| Context Recall | 0.750 | 0.812 | +0.062, new high |

**This confirms the Phase 1.1 diagnosis was right**: the bottleneck was never prompt wording, it was retrieval
consistency. C14 (RIL Net Debt/EBITDA) and U6 (Adani capex %) — both false refusals Phase 1 introduced and
Phase 1.1's carve-out couldn't fix — now answer correctly with full citations, **with zero prompt changes**.
Reranking fixed what two rounds of prompt tuning couldn't, because giving the model a bigger, better-ranked
candidate pool made the right chunk show up reliably instead of sometimes.

**What's still broken, read from raw answers, not inferred from scores** — 5/33 near-zero-relevancy rows
(down from 8/33 in Phase 1/1.1), composition now qualitatively different and better:
- **C17** (Tata Motors) — correct out-of-corpus refusal, not a defect, expected to stay near-zero.
- **C7** (APSEZ international ports + NQXT date) and **C16** (comparative RIL vs APSEZ revenue) — still exhaust
  `maxIterations=4` and hit the fallback. Both are baseline's original hard-failure trio (with U12, which now
  answers correctly). C16 specifically looks like single-query bias on a two-entity question — the multi-query
  retrieval item (#4, deferred) is the direct fix.
- **C4** (APSEZ dividend) and **U1** (adjusted EPS FY27E) — genuine misses, honestly reported as "don't know"
  rather than hallucinated (U1 even surfaces the adjacent correct figure it *did* find). Chunk-boundary/labeling
  issue more than a ranking issue — atomic-fact chunking (#2, deferred) is the more direct fix for these, not
  more reranking.

**Reliability held**: 0/33 hard failures, same as Phase 1/1.1.

**Recommended next step, in order**: (1) multi-query retrieval — directly targets C16's class of failure and is
buildable the same way as reranking (extend the sub-workflow, no new credentials, no re-ingestion); (2) atomic-fact
chunking — bigger lift, needs a decision on re-ingesting the `documents` table, targets C4/U1's class of failure
and the residual faithfulness/relevancy gap vs baseline; (3) hybrid search — needs direct Supabase SQL access
first, so it's blocked until that access exists, independent of eval results.

## 11. Ablation (2026-07-06) — isolating the widening lever from the reranking lever

Phase 2 changed two things simultaneously: topK 8→20 (wider candidate pool) *and* added an LLM rerank-and-trim
step. Ran a third configuration to isolate them — same topK=20 vector search, but skip reranking entirely and
hand all 20 raw candidates to the agent unfiltered (temporary sub-workflow, `RAG Retrieve Tool (Ablation -
Raw20 NoRerank)`, deleted after this run — full raw results kept in `2026-07-06_ablation_raw20.json` /
`raw_2026-07-06_ablation_raw20.json`).

| Metric | Phase 1.1 (topK=8) | Ablation (topK=20, no rerank) | Phase 2 (topK=20→rerank→8) |
|---|---|---|---|
| Faithfulness | 0.744 | 0.808 | 0.843 |
| Answer Relevancy | 0.651 | 0.681 | 0.752 |
| Context Precision | 0.510 | **0.460** | 0.795 |
| Context Recall | 0.750 | 0.756 | 0.812 |

**Widening alone is a net negative for precision** (0.510 → 0.460) — more raw candidates just means more noise
handed to the agent unfiltered. Recall and faithfulness tick up slightly (bigger pool means the right chunk is
present more often, and more surrounding context modestly reduces hallucination), but essentially all of Phase
2's real win — the +0.285 precision jump and most of the answer-relevancy recovery — comes from the reranking
step, not from having a larger candidate pool. This closes out any open question about whether reranking is
pulling its weight versus just having a bigger topK: it is, and widening without it would have shipped a worse
config than Phase 1.1's baseline on the metric that mattered most.

No action item — this was a validation exercise, not a source of new backlog items. Confirms reranking (already
shipped) is the correct lever and multi-query retrieval / atomic-fact chunking (both still deferred, see
section 10) remain the right next candidates, not a revert of any kind.

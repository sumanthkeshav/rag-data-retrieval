# RAG Fetch — Workflow Context

---

## Workflows

| Workflow | ID | File | Status |
|---|---|---|---|
| Company Data Query | `p76Ay7xTNxDFjDIz` | `company-data-query.json` | **Active** (published 2026-07-03) |
| RAG Retrieve+Rerank Tool | `RnPspnSIw2HGss6i` | `rag-retrieve-rerank-tool.json` | **Active** (published 2026-07-06) — sub-workflow, called as a tool by Company Data Query's AI Agent |

Same workflow tracked as "Company Data Query" in the root `CLAUDE.md`. This folder holds its exported JSON and node-level context.

---

## Node Graph (18 real nodes + 7 sticky notes, three trigger types, plus a second sub-workflow)

```
[Ingestion — manual bulk backfill]
When clicking 'Execute workflow' (manualTrigger)
  └─ Get Company Names (Google Drive, list folders in "Finance Data Retrieval")
       └─ Get File Names (Google Drive, list files inside each company folder — folderId = $json.id)
            └─ HTTP Request (Drive API, GET .../files/{{ $json.id }}?alt=media — downloads file content)
                 └─ Loop Over Items (SplitInBatches)
                      └─ Supabase Vector Store (mode=insert)  ─┐
                      Supabase Vector Store ──▶ loops back to Loop Over Items

[Ingestion — automatic, per company folder]
Trigger - New File (Adani Ports)             (googleDriveTrigger, specificFolder, fileCreated, polls every 1 min)
Trigger - New File (Reliance Industries)     (googleDriveTrigger, specificFolder, fileCreated, polls every 1 min)
  Both ──▶ HTTP Request (same download node as the manual path, shared)
                 └─ Loop Over Items ──▶ Supabase Vector Store (mode=insert)  ─┘
                      ├─ Embeddings OpenAI (ai_embedding)
                      └─ Default Data Loader (dataType=binary)
                           └─ Recursive Character Text Splitter (ai_textSplitter)

[Query — chat trigger]
When chat message received (chatTrigger)
  └─ AI Agent (DeepSeek v4-flash, system prompt: "finance data analyst", maxIterations=4, onError=continueErrorOutput)
       ├─ DeepSeek Chat Model (ai_languageModel)
       ├─ Simple Memory (ai_memory, buffer window)
       ├─ Retrieve + Rerank Tool (ai_tool, Call n8n Sub-Workflow Tool → RAG Retrieve+Rerank Tool, see below)
       └─ [error output] Fallback - No Answer (Set node)

  Supabase Vector Store1 (mode=retrieve-as-tool, topK=8) — DISCONNECTED, kept for rollback (see Known Issues #8)
       └─ Embeddings OpenAI1 (ai_embedding)
```

```
[Sub-workflow: RAG Retrieve+Rerank Tool — id RnPspnSIw2HGss6i, called by the AI Agent above as a tool]
When Executed by Another Workflow (input: query)
  └─ Supabase Vector Store (Get Many) (mode=load, topK=20, table "documents", fn match_documents)
       ├─ Embeddings OpenAI2 (ai_embedding)
       └─ Format Candidates (Code — numbers the 20 candidates, carries query forward)
            └─ Rerank (Basic LLM Chain — asks DeepSeek to score all 20 candidates 0-10 for relevance)
                 ├─ DeepSeek Chat Model2 (ai_languageModel)
                 └─ Parse & Select Top 8 (Code — parses scores, sorts, keeps top 8, formats + returns to caller)
```

Ingestion populates the Supabase `documents` table; the chat agent reads it via a two-stage retrieve+rerank tool. Two ways to trigger ingestion — manual bulk backfill (re-lists and re-embeds *everything*, no dedup) or automatic per-file triggers scoped to individual company folders — both converge on the same `HTTP Request` → `Loop Over Items` → `Supabase Vector Store` pipeline, so there's no duplicated download/chunk/embed logic.

Nodes are laid out on-canvas in 6 color-coded buckets, each with a sticky note describing its module (plus one overview note spanning the top):

| # | Bucket | Nodes | Color |
|---|---|---|---|
| 1 | Trigger & Company/File Discovery (manual backfill) | Manual Trigger, Get Company Names, Get File Names | 4 |
| 1b | Auto-Trigger: New File Per Company | Trigger - New File (Adani Ports), Trigger - New File (Reliance Industries) | 1 |
| 2 | Fetch File Content | HTTP Request | 7 |
| 3 | Chunk, Embed & Insert | Loop Over Items, Supabase Vector Store (insert), Embeddings OpenAI, Default Data Loader, Recursive Character Text Splitter | 5 |
| 4 | Chat Trigger & AI Agent | When chat message received, AI Agent | 6 |
| 5 | Agent Model, Memory & Retrieval Tool | DeepSeek Chat Model, Simple Memory, Retrieve + Rerank Tool; Supabase Vector Store1 + Embeddings OpenAI1 kept in the same area but disconnected (rollback) | 3 |

---

## Key Node Details

### Get Company Names / Get File Names (Google Drive)
- Source folder: **"Finance Data Retrieval"** (`1COKLo1RGcBTco4etIWfJ0Sc-_N72AZSw`) in Google Drive
- Two-level structure: `Get Company Names` lists subfolders (one per company), `Get File Names` lists files inside each (`folderId: {{ $json.id }}`)
- Credential: Google Drive OAuth2 (`Google Drive account`)

### HTTP Request (file download)
- `url: https://www.googleapis.com/drive/v3/files/{{ $json.id }}?alt=media`
- `authentication: predefinedCredentialType`, `nodeCredentialType: googleOAuth2Api` — uses a separate Google OAuth2 credential, not the Drive-node credential
- Downloads raw file bytes for the text splitter / data loader downstream
- Shared by both ingestion paths — works for either input shape (`Get File Names` search result or a Drive Trigger `fileCreated` event) because both provide a Drive file item with `.id`

### Trigger - New File (Adani Ports) / Trigger - New File (Reliance Industries) (googleDriveTrigger)
- Added 2026-07-03 to auto-trigger ingestion instead of relying only on the manual bulk backfill
- Each watches **one specific company subfolder** (`triggerOn: specificFolder`, `event: fileCreated`), polling every minute (n8n's default Poll Times mode for this node — there is no true instant webhook push here, just a ~1 min-latency poll)
- **Hard limitation, confirmed against this n8n instance** (not just docs): the Google Drive Trigger node here only supports `specificFile` or `specificFolder` — there is no "watch entire Drive" / "any file or folder" mode, despite that appearing in some schema references. `specificFolder` mode explicitly does **not** fire for changes inside subfolders (n8n shows this as an inline warning on the node)
- Because files live two levels down (`Finance Data Retrieval / {Company} / file.pdf`), a single trigger on the parent folder can't see per-company files — hence one trigger node per company folder, each pointed directly at that company's subfolder ID
- **Consequence: adding a new company folder under "Finance Data Retrieval" does NOT get picked up automatically.** You must add one more `Trigger - New File (...)` node (copy an existing one, swap `folderToWatch` to the new company's folder ID, same credential) — otherwise files dropped into that new folder will only be ingested via the next manual bulk run
- Current folder IDs: Adani Ports = `1hxQz4CGQVsvPBAjDDe9uqYzDkCON2GYN`, Reliance Industries = `1HrTi-bdxIupubPf0ypCPk64DSZ94gEU9`
- Credential: Google Drive OAuth2 (`Google Drive account`), same as `Get Company Names`/`Get File Names`

### Supabase Vector Store (insert mode)
- `tableName.value: "documents"` — points at the same table the retrieval node (`Supabase Vector Store1`) reads from. Was previously broken (`tableName.value == "="`, an unresolved expression); fixed 2026-07-03
- Embeddings: OpenAI (`text-embedding-ada-002` default), chunked via Recursive Character Text Splitter → Default Data Loader (`dataType: binary`, `textSplittingMode: custom`)

### When chat message received (chatTrigger)
- `public: true` (set 2026-07-04) — the chat webhook is now publicly callable at `http://localhost:5678/webhook/c7d14f4c-837d-456c-aa71-d3531068b41b/chat` (`POST {"chatInput": "...", "sessionId": "..."}` → `{"output": "..."}`), no authentication. Enabled to let the RAGAS eval harness (`evals/run_eval.py`) script questions through instead of manual UI clicks. Since this is `localhost` only, not exposed to the internet — fine for now, but revisit before this instance is ever made reachable externally.

### AI Agent (chat flow)
- **Phase 1 system prompt (updated 2026-07-04)** — rewritten per `evals/IMPROVEMENT_PLAN.md` to add: retrieval discipline (call the tool at most twice, then stop), grounding (state only what's literally in retrieved context, don't infer across quarters/columns), citation requirement (name the source doc/figure per claim), explicit refusal policy (say so if data isn't available, don't guess), scope boundary (decline investment advice), and lead-with-the-answer style. Full text in the live workflow / `company-data-query.json`.
- **Scope boundary extended 2026-07-06 — cross-company comparison declined by product decision, not just a retrieval limitation.** Added a line under WHEN YOU DON'T HAVE THE ANSWER instructing the agent to recognize a comparison/contrast question across the two companies in the corpus (e.g. "which company had higher revenue") from the question text alone, decline immediately without calling the retrieval tool, and suggest asking about each company separately. Follow-up to the ablation work in `evals/IMPROVEMENT_PLAN.md` section 11: multi-query retrieval (the technical fix for comparison questions) was deliberately **not built** — comparison support was ruled out of scope for this product rather than solved architecturally. `evals/test_set.json` C16 was reclassified from a `comparative` question with a factual ground truth to a `refusal` question (matching C17/C18), since a decline is now the correct, expected answer, not a failure. Verified manually: the comparison question is now declined in ~4s with zero tool calls, versus previously exhausting `maxIterations=4` (~30s+) before the generic `Fallback - No Answer` fired.
- `maxIterations: 4` (down from 10, 2026-07-04) — caps a runaway retry loop at ~4 tool calls instead of 10, so a failure surfaces in ~10s instead of burning 150K+ tokens.
- `onError: "continueErrorOutput"` (added 2026-07-04) — when the agent still hits max iterations despite the prompt instruction (confirmed in testing: the model doesn't reliably self-stop after 2 calls, it keeps reformulating), the error now routes to **Fallback - No Answer** (a Set node) instead of hard-erroring. Returns `{"output": "I wasn't able to retrieve enough information..."}` in the same shape a normal answer would, so callers (including `evals/run_eval.py`) don't need special-case handling for this failure mode.
- Model: DeepSeek v4-flash (project default)
- Memory: Simple Memory (buffer window, no custom session key configured)
- Tool (2026-07-06 onward): **Retrieve + Rerank Tool** (`@n8n/n8n-nodes-langchain.toolWorkflow`, Call n8n Sub-Workflow Tool), calling the `RAG Retrieve+Rerank Tool` sub-workflow (id `RnPspnSIw2HGss6i`) instead of hitting Supabase directly. Input `query` is auto-populated by the agent via `$fromAI('query', ...)`. See the "RAG Retrieve+Rerank Tool" section below for what happens inside.
- Old tool (pre-2026-07-06): `Supabase Vector Store1`, `retrieve-as-tool`, table `documents`, Supabase RPC `match_documents`, `topK: 8` — **disconnected from the AI Agent, node kept on canvas for rollback**. Its `Embeddings OpenAI1` companion node is also just sitting disconnected. To roll back to direct retrieval: reconnect `Supabase Vector Store1`'s `ai_tool` output to `AI Agent` and disconnect `Retrieve + Rerank Tool`.

### Fallback - No Answer (Set node, added 2026-07-04)
- Wired to `AI Agent`'s error output (`main[1]`). Only fires when the agent errors out (still possible — see Known Issues #6). Produces a single `output` field so the response shape matches a normal successful answer.

### RAG Retrieve+Rerank Tool (sub-workflow, id `RnPspnSIw2HGss6i`, added 2026-07-06)
A separate n8n workflow, called by `Company Data Query`'s AI Agent as a tool (via Call n8n Sub-Workflow Tool). Built for Phase 2 of `evals/IMPROVEMENT_PLAN.md` — reranking was the only Phase 2 item that was both high-leverage and buildable without new credentials or re-ingesting existing data (see `evals/RESULTS.md` 2026-07-06 section for the eval result and `evals/IMPROVEMENT_PLAN.md` section 10 for what's deferred and why).
- **When Executed by Another Workflow** — trigger, single input field `query` (string).
- **Supabase Vector Store (Get Many)** (`mode: load`, `topK: 20`, table `documents`, RPC `match_documents`) — retrieves a much larger candidate pool than the old direct-tool's `topK: 8`. Needs its own `Embeddings OpenAI2` node (`ai_embedding`) — same OpenAI embeddings model as ingestion; keep in sync (see Known Issues #1).
- **Format Candidates** (Code node) — numbers the 20 candidates `[0]`...`[19]`, builds a plain-text list for the rerank prompt, and re-reads `query` from the trigger node by name (`$('When Executed by Another Workflow')`) since the vector store node's output doesn't carry it forward.
- **Rerank** (Basic LLM Chain, `promptType: define`) — one call to DeepSeek Chat Model2, asks it to score every one of the 20 candidates 0-10 for relevance to the query, return a JSON array `[{"index": n, "score": n}]`.
- **Parse & Select Top 8** (Code node) — parses the JSON out of the LLM's response (defensively, via regex, in case of stray text around it), maps scores back onto the original candidates, sorts descending, keeps the top 8. Returns `{ output: "<formatted top-8 text with per-chunk source citations>", contexts: [...] }` — `output` is what the agent actually reads; `contexts` (the raw top-8 pageContent strings) exists purely so `evals/run_eval.py` can pull them for RAGAS scoring (see below). If the LLM's scoring response fails to parse, every candidate gets score 0 and the original vector-similarity order is preserved (degrades gracefully to "top 8 by similarity", the old behavior) rather than erroring.
- **No error handling wired** (`onError` not set on any node here) — a failure inside this sub-workflow currently propagates up as a tool-call error to the AI Agent, which is caught by `AI Agent`'s own `onError: continueErrorOutput` → `Fallback - No Answer`. Acceptable for now since the outer fallback already covers it, but worth a dedicated look if this sub-workflow grows more steps.

**Eval harness impact**: `evals/run_eval.py`'s `get_contexts()` used to read a node named `Supabase Vector Store1` from the *main* workflow's execution — that stopped working the moment retrieval moved into this sub-workflow (it has its own, separate execution record). Fixed 2026-07-06: `get_contexts()` now looks up the sub-workflow's own recent executions (by `RERANK_SUBWORKFLOW_ID`, filtered to ones started after the question's request time, to correctly capture cases where the agent calls the tool more than once per question) and reads the `contexts` array off `Parse & Select Top 8`'s output.

---

## Known Issues

1. Ingestion and query use **different Supabase Vector Store nodes with independent embeddings nodes** (`Embeddings OpenAI` vs `Embeddings OpenAI1`) — if embedding model/dimensions ever diverge between the two, retrieval will break silently (dimension mismatch or poor recall). Keep both on the same OpenAI embeddings model.
2. Workflow was activated 2026-07-03 — the 2 Drive Triggers now poll every minute and the chat trigger is live.
3. **No dedup anywhere in ingestion.** Neither the manual bulk path nor the auto-trigger path checks whether a file was already embedded — re-running the manual backfill re-embeds and re-inserts every file again (duplicate vectors in `documents`), and there's no ledger of already-ingested file IDs.
4. **New company folders need a manual workflow edit.** See "Trigger - New File (...)" above — the auto-trigger path only covers Adani Ports and Reliance Industries today. A file dropped into any other/new company subfolder is silently missed by automation until the next manual bulk run.
5. Last test run (2026-07-03) hit an **environment error**, not a workflow bug: `Default Data Loader` failed with "The API version '5.4.296' does not match the Worker version '5.3.31'" — an n8n main-process/task-runner version mismatch on this local instance. **Still unresolved as of 2026-07-06** — an upgrade attempt (`n8n@2.27.4` → `n8n@2.28.7`) was tried and reverted. On this machine, `npm install -g n8n@latest` (2.28.7) produces a fatal, fully reproducible startup error — `Package subpath './utils/uuid' is not defined by "exports" in .../@langchain/core/package.json` — confirmed via a completely clean `npm uninstall -g n8n` + fresh `npm install -g n8n@latest`, not just a stale-install artifact: the published 2.28.7 dependency tree itself ships 4 different nested `@langchain/core` versions (1.2.1, 1.1.41, 0.2.36, 0.1.63) and 2 `@langchain/community` versions (1.1.27, 0.0.57) that don't resolve cleanly. **Do not attempt this upgrade again without first checking whether a newer n8n patch release has fixed it** — rolled back to `n8n@2.27.4` (pinned) to restore service; this leaves the original task-runner mismatch in place, unfixed. Real downtime incurred during the failed attempt: ~3:32pm–4:58pm 2026-07-06 while n8n was completely unreachable (both chat agent and NIFTY 50 Alerts). Workflow/execution data in `~/.n8n` was untouched throughout — only the global npm package was affected.
6. **Max-iteration loop — mostly resolved by Phase 2 reranking, 1 known residual case.** `topK` 4→8 (2026-07-03) cut the failure rate from ~100% to ~9%. Two rounds of prompt tuning (Phase 1, Phase 1.1) didn't reduce it further — root cause turned out to be retrieval consistency, not prompt wording (see `evals/IMPROVEMENT_PLAN.md` section 8). Phase 2's reranking sub-workflow (2026-07-06, see "RAG Retrieve+Rerank Tool" above) fixed the two questions this previously broke on that had a fact reliably present in the corpus (C14, U6 — see `evals/RESULTS.md`). One harder case still hits `maxIterations=4` and falls back gracefully: **C7** (a multi-part factual question needing 2+ distinct facts from the same document). **C16** (a comparative question spanning both companies) is no longer in this bucket — as of 2026-07-06 it's an intentional fast decline via the scope-boundary prompt change above, not a retrieval failure; multi-query retrieval (the technical fix that would have targeted C16) was deliberately not built since cross-company comparison was ruled out of product scope instead (see `IMPROVEMENT_PLAN.md` section 11).
7. **Source-attribution ambiguity**: the chat agent will sometimes answer from the Bobcaps broker "Adjusted PAT" figure (e.g. ₹3,300 Cr for APSEZ Q4 FY26) rather than the company's own reported PAT (₹3,308 Cr) — both are legitimately present in the corpus from different source documents. The Phase 1 citation requirement mostly addresses this (the agent now names which report a figure came from), but the underlying corpus ambiguity is unchanged.
8. **Some facts still don't surface even with reranking** (e.g. APSEZ dividend per share, APSEZ adjusted EPS FY27E — see `evals/RESULTS.md` 2026-07-06 section, questions C4/U1). The agent honestly reports it can't find these rather than guessing, which is the desired failure mode, but the underlying gap looks like a chunk-boundary/granularity issue (the exact labeled figure isn't cleanly isolated in how the source table was chunked) rather than a ranking issue — reranking can only promote chunks that exist; it can't fix a fact that's split across or buried inside a chunk. Atomic-fact chunking (deferred Phase 2 item) is the more direct fix, but requires re-ingesting the `documents` table.

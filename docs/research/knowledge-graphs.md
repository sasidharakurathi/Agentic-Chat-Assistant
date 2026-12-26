# Knowledge graphs for Assistant Studio: what the evidence supports and what to build

27 October 2026. Internal-only direction. Produced by a research workflow: three codebase readers (the knowledge and retrieval side, the agent side, and the web app), four web researchers (graph RAG evidence, graphs as agent memory, graph storage on Postgres, and what enterprise products ship), an architecture sketch, a feature list of 18 ideas, and two adversarial reviewers who checked the sketch and every feature against the code. Read-only: nothing in the app changed.

**How to read this:** file and line references come from the codebase readers and the reviewers, who read the code but ran nothing. Benchmark numbers are as reported by their sources. Numbers from a method's own authors or from a vendor are hypotheses until someone replicates them. Items marked *unverified* must be checked before anyone builds on them. Every cost figure is arithmetic from list prices, not a measurement. Any real-API trial needs the user's go-ahead first, and dev stays on `AGENT_DRIVER=fake` and `RAG_OFFLINE=1`.

## 1. Summary

**Does Assistant Studio have a knowledge graph today?** No. The only knowledge graph in the product is the MCP "Memory (knowledge graph)" preset, the standard `@modelcontextprotocol/server-memory` server (apps/api/app/mcp/presets.py:89-101). It is unrelated to the knowledge base. It runs in the runner's private temp directory, which is deleted when the session ends, and each turn opens a new connection (mcp/runner.py:29; agent/caps_mcp.py:24-28), so in practice its graph lasts one turn. Other graph-shaped structures exist but hold no knowledge: the builder canvas, the version manifest, the citation registry, the cached database schemas with their foreign keys, and the groups-to-sources access mapping.

**A correction to the brief.** The brief for this research said Assistant Studio has an org knowledge library. It does not. `DataSource.assistant_id` is NOT NULL (apps/api/app/models/rag.py:44-46), and the library was deferred (docs/INTERNAL_PLAN.md:259-263). Every source, document and chunk belongs to one assistant, so any graph would too.

**Recommendation.** Do not build a knowledge graph yet. The research is consistent: graphs help some multi-hop, comparison and temporal questions, and tie or lose on single-fact questions, which make up most helpdesk and policy traffic. Graphs built on community summaries also collapse on questions that have no answer. Assistant Studio already has the strong baseline most graph papers never beat: hybrid search, Voyage rerank, contextual chunk notes, and an agent that searches several times per turn. So:

1. **Measure first** (KG-0, 4-5 days, no graph code). Tag eval cases by question type, score retrieval per turn instead of per call, make eval scoring use the version's frozen documents, and add a one-sentence follow-up-search hint to the kb_search prompt. Run the go/no-go on the prod stack, with the user's go-ahead for the spend.
2. **Only if bridge questions still fail**, build a free, deterministic entity index in plain Postgres tables and test it as an eval-only retrieval experiment (KG-1, about 2-5 weeks depending on scope). The first thing to measure is whether graph candidates survive the reranker at all. Both reviewers expect most will not.
3. **Ship graph surfaces, typed extraction on Haiku 5.5 and an agent tool only on per-type eval evidence**, through the normal version approval.

No Apache AGE, no separate graph database, no community summaries, no Person entities, no graph-backed conversation memory, and no MCP exposure of the graph. Most of the user-visible value in the feature list (source owners and review-by dates, a readable diff of knowledge changes, memory lineage) turned out not to need a graph, and can ship on its own.

## 2. What the research says

### 2.1 Where graphs help

- **Multi-hop temporal and comparison questions.** On MultiHop-RAG with Llama-3.1-8B, graph local search beat plain RAG on temporal questions (50.60 vs 30.70) and comparison questions (60.63 vs 57.59). At 70B, feeding both contexts ("Integration") reached 77.62 against 71.17 for GraphRAG and 65.77 for RAG, at roughly double the context cost. Han et al., https://arxiv.org/abs/2502.11371 (2025-02-17, v3 2026-03).
- **Graphs that rank passages.** HippoRAG 2 averaged 59.8 F1 against 57.0 for NV-Embed-v2 dense retrieval over 7 datasets, with passage recall@5 of 78.2 against 73.4. Its largest win was 2Wiki (71.0 vs 61.5). https://arxiv.org/abs/2502.14802 (2025-02-20, v2 2025-06-19). The dense baseline had no reranker and no contextual notes. Assistant Studio has both.
- **Complex reasoning and summarization.** GraphRAG-Bench (ICLR 2026), Novel corpus: complex reasoning scored 42.93 for RAG, 53.38 for HippoRAG 2 and 50.93 for MS-GraphRAG. Contextual summarization scored 51.30 for RAG and 64.40 for MS-GraphRAG. https://arxiv.org/abs/2506.05690 (2025-06, v3 2026-02).
- **Single-shot multi-hop, small readers.** "Do We Still Need GraphRAG?" found graph RAG led dense retrieval by about 27 points on multi-hop QA when searching once, but only by 0.47 on general QA. Agentic search cut the multi-hop gap by about 32% relative, and larger readers narrowed it further. https://arxiv.org/abs/2604.09666 (2026-04). Caveats: the dense baseline names no reranker, the readers are 3B-32B, and the paper's tables are internally inconsistent.
- **Global "themes" questions.** The original GraphRAG paper's global search beat vector RAG on comprehensiveness (72-83% win rate) and diversity (62-82%) by LLM judge. Under the paper's own claim-based metrics, though, there was no significant difference from plain map-reduce over the raw chunks. The measured advantage was query-time tokens (26,657 against about 1.01M). https://arxiv.org/abs/2404.16130 (2024-04-24, v2 2025-02-19).

### 2.2 Where they don't

- **Single-fact questions.** Han et al., NQ F1: plain RAG 64.78, GraphRAG local 63.01, HippoRAG 2 61.03, GraphRAG global 54.48, KG triplets alone 34.28.
- **Fact retrieval.** GraphRAG-Bench: RAG with rerank 60.92, HippoRAG 2 60.14, MS-GraphRAG 49.29. On the Medical set, MS-GraphRAG global scored 16.42 against 63.72 for RAG without rerank.
- **Questions with no answer.** On MultiHop-RAG null queries, where the right reply is "insufficient information": plain RAG 96.01%, HippoRAG 2 85.71%, GraphRAG local 80.07%, GraphRAG global 19.27% (Han et al.; null-query definition from https://arxiv.org/abs/2401.15391, 2024-01-27). Global summaries make the model answer questions it should decline.
- **A unified comparison of 12 methods.** Zhou et al. (PVLDB 2025) found only RAPTOR, a tree of summaries rather than a KG, consistently beat vanilla RAG on specific QA. On HotpotQA vanilla scored 50.78 against 33.06 for GraphRAG local. GraphRAG global ranked first on abstract QA but cost 521 s and 353,889 tokens per query, against 9.1 s and 1,680 tokens. https://arxiv.org/abs/2503.04338 (2025-03-06, v2 2026-04-27).
- **Against hybrid search plus rerank in real domains.** Two 2026 studies. On silicon-detector literature, hybrid sparse-dense retrieval gave the best evidence recovery (Hit@5 0.917 and 0.951) and graph expansion was "best employed as a discovery layer". In a scientific-facility study the graph channel's gains were "marginal", while removing the cross-encoder reranker cut strict vital recall by 32.8%. https://arxiv.org/abs/2606.24725 (2026-06-23, v4 2026-10-21); https://arxiv.org/abs/2607.24663 (2026-07-27).
- **Small corpora.** Anthropic's contextual retrieval (contextual embeddings, contextual BM25 and reranking) cut top-20 retrieval failures by 67%, and Anthropic advises putting a knowledge base under 200k tokens straight into the prompt. https://www.anthropic.com/engineering/contextual-retrieval (2024-09-19). Zeng et al. found graph gains over plain RAG grow with dataset size (https://arxiv.org/abs/2506.06331, 2025-05-31). Assistant Studio's shipped sample knowledge bases are about 2,200 characters each (apps/api/app/samples/it-helpdesk.json, store-support.json).

### 2.3 Extraction quality and cost

- **LLM-built graphs miss a third of the answers.** Only about 65.8% (HotpotQA) and 65.5% (NQ) of answer entities exist in the LLM-built KG at all. Retrieval accuracy on HotpotQA was 0.886 for RAG, 0.698 for triplets plus text and 0.392 for triplets alone. https://arxiv.org/html/2502.11371v2.
- **GraphRAG's extractor is weak and its relations rarely repeat.** It scored 47.80% on the MINE benchmark against 66.07% for KGGen, and on 1M characters produced 981 relations with 966 distinct edge types. https://arxiv.org/abs/2502.09956 (2025-02, v2 2025-11-06).
- **GraphRAG does no real entity resolution.** It merges entities only when title and type match exactly. https://microsoft.github.io/graphrag/index/default_dataflow/ (accessed 2026-10-27). LLM extraction is about 75% of its indexing cost, and its cheap noun-phrase option is "quite a bit noisier". https://microsoft.github.io/graphrag/index/methods/.
- **GraphRAG is in maintenance mode.** The README says the project is "largely in maintenance mode" (https://github.com/microsoft/graphrag; PyPI 3.3.0 on 2026-10-08). Its incremental update can force much of the index to be recomputed, and no delete path is documented. https://www.microsoft.com/en-us/research/blog/moving-to-graphrag-1-0-streamlining-ergonomics-for-developers-and-users/ (2024-12-16).
- **Cheap graphs exist.** LinearRAG drops relation labels and runs Personalized PageRank over an entity, sentence and passage graph with no extra LLM tokens (https://arxiv.org/abs/2510.10114, ICLR 2026). LazyGraphRAG indexes with noun phrases and co-occurrence at an indexing cost Microsoft reports as equal to vector RAG (https://www.microsoft.com/en-us/research/blog/lazygraphrag-setting-a-new-standard-for-quality-and-cost/, 2024-11-25). That figure is self-evaluated: GraphRAG-Bench's own implementation used about 591k indexing tokens.
- **Context per query (GraphRAG-Bench).** Vanilla RAG 879 tokens, HippoRAG 2 1,008, GraphRAG local 38,707, LightRAG 100,832, GraphRAG global 331,375.
- **Build cost per 1M corpus tokens** ("Do We Still Need GraphRAG?"): GraphRAG $13.19, RAPTOR $6.38, HippoRAG 2 $2.85, LinearRAG $0.
- **Claude prices** (https://platform.claude.com/docs/en/about-claude/pricing, accessed 2026-10-27): Haiku 5.5 $0.10 input / $0.50 output per MTok for prompts up to 100k tokens, Haiku 4.5 $1/$5, Sonnet 5.5 $2/$10, Batch API 50% off. Models from 4.7 on use a tokenizer that yields about 30% more tokens for the same text (the 30% applied to the 5.5 models is *unverified*; count tokens on samples). A schema-guided extraction pass on Haiku 5.5 comes to roughly $0.20-0.40 per 1,000 pages (arithmetic, see §3.13).

### 2.4 Security and permissions

- **Relation poisoning.** GragPoison poisons relations that many queries share and reached up to 98% attack success with less poisoning text than ordinary RAG poisoning. https://arxiv.org/abs/2501.14050 (IEEE S&P 2026; v4 2025-10-14).
- **Leaks through shared entities.** Vector-seeded graph expansion leaks across tenants through naturally shared entities (vendors, systems) at 2 hops, with Retrieval Pivot Risk 0.95, while vector-only retrieval with metadata prefilters leaked nothing. Re-checking authorization at the expansion boundary cut the leak to about 0. https://arxiv.org/abs/2602.08668 (2026-02-09).
- **Structured leakage.** Graph RAG leaks less raw text but is "significantly more vulnerable" to extraction of entity and relation structure. https://arxiv.org/abs/2508.17222 (2025-08-24).
- **Deletion needs provenance.** A LightRAG code comment marked delete-by-document deprecated because it "is not working properly for most storage implementations" (https://huggingface.co/spaces/rm-lht/lightrag/commit/a346fa4e2b6695bfbce5b42a90d8981f7789bc44, 2025). Per-mention provenance is what makes graph deletion tractable.
- **Filtering is not erasure.** Engineering guidance (low confidence) says entities derived from personal data are themselves erasure targets, and that filtering at query time does not erase them (https://tianpan.co/blog/2026-04-20-gdpr-llm-memory-erasure-vector-database, 2026-04-20). India's DPDP Rules were notified on 2025-11-13, and erasure duties bind from 2027-05-13 (https://dpdpa.com/dpdparules/rule8.html).

### 2.5 Storage options in the field

- **LightRAG moved its Postgres graph to plain tables.** Release v1.5.6 added PGTableGraphStorage, with no Apache AGE, as the preferred Postgres graph store (https://newreleases.io/project/github/HKUDS/LightRAG/release/v1.5.6, about 2026-08; exact date *unverified*).
- **Apache AGE is still settling.** 1.7.0 (2026-01-21) added Row Level Security. Upstream 1.8.0 was still at rc0 with variable-length-path speed and correctness fixes, and EDB's 1.8.0 (2026-08-11) is PostgreSQL 18 only. AGE needs `LOAD 'age'` and a `search_path` change on every connection, and the official image has no pgvector. https://age.apache.org/release-notes; https://www.enterprisedb.com/docs/pg_extensions/apache_age/rel_notes/apache_age_1.8.0_rel_notes/; https://age.apache.org/age-manual/master/intro/setup.html. A production team saw 3-5 s variable-length path queries and replaced them with fixed-depth traversals (https://daily.dev/posts/migrating-graph-operations-to-apache-age-from-writes-to-reads-hhy7mnjlm, 2026-04-16).
- **Kuzu is gone upstream.** Its repo was archived on 2025-10-10 after Apple agreed to buy the company (https://betakit.com/apple-strikes-deal-to-acquire-canadian-database-software-startup-kuzu/, 2026-02-12). The LadybugDB fork is young.
- **Dedicated graph databases gate security.** Neo4j Community is GPLv3 and has no fine-grained security (https://neo4j.com/docs/operations-manual/current/introduction/). Memgraph is BSL with label permissions in Enterprise (https://memgraph.com/pricing). FalkorDB is SSPL (https://docs.falkordb.com/References/license.html).
- **Postgres 16 is enough for shallow traversal.** Recursive CTEs support the CYCLE and SEARCH clauses (https://www.postgresql.org/docs/16/queries-with.html), and pg_trgm's GiST index supports nearest-neighbour ordering for candidate matching (https://www.postgresql.org/docs/16/pgtrgm.html).

### 2.6 What products ship

- **Commercial products deliver graph value as cards, not canvases.** Examples: Rovo Knowledge Cards and inline Definitions (https://www.atlassian.com/software/rovo/features, accessed 2026-10-27), Gemini Enterprise's People and Organization panels (https://docs.cloud.google.com/gemini/enterprise/docs/use-knowledge-graph-search?hl=en, 2026-10-26), and Glean's profile widgets (https://docs.glean.com/user-guide/people/customizing-your-glean-profile, 2026-09-25). Glean says about 1 in 10 enterprise searches are about people (https://docs.glean.com/security/knowledge-graph).
- **Auto-harvested topic pages failed.** Microsoft retired Viva Topics on 2025-02-22 after curation of harvested topics proved unmanageable (https://office365itpros.com/2024/02/23/viva-topics-retirement/).
- **Inferred expertise needs controls.** Microsoft People Skills shows inferred skills grey and confirmed ones blue, with soft and hard disable controls used in works-council regions (https://learn.microsoft.com/en-us/copilot/microsoft-365/people-skills-sharing-inferencing-controls, 2026-10-26).
- **Self-hosted chat platforms mostly lack graphs.** Onyx merged a flag-only Knowledge Graph v1 with no UI (https://github.com/onyx-dot-app/onyx/pull/4626, 2025-06-08). Dify, Open WebUI and n8n have no native KG, and Langflow's "Graph RAG" only infers edges from metadata. RAGFlow ships a native KG per dataset, with entity resolution and community reports off by default because of token cost (https://ragflow.io/docs/construct_knowledge_graph). LightRAG's WebUI expands neighbours on click. None of them puts approvals or governance around the graph.
- **Per-answer explanations exist only at graph vendors.** FalkorDB attaches a small graph to each answer (https://docs.falkordb.com/genai-tools/graphrag-server.html), and Neo4j's LLM Graph Builder has a "Details" view (https://neo4j.com/blog/developer/knowledge-graph-builder-first/, 2025-02-05). No rigorous study shows that answer-path explanations raise trust or task success.
- **Conflict detection and jargon definitions ship without a graph.** Bloomfire (https://bloomfire.com/blog/conflicting-content-detection-guide/) and Leena AI's Policy Conflict Analysis (https://docs.leena.ai/docs/conflict-analysis-within-km) work at chunk level, and Rovo ships inline definitions.
- **Never draw the whole graph.** Start from a search, show context, and offer about five directions to expand (van Ham and Perer, InfoVis 2009, https://dig.cmu.edu/publications/2009-doigraphs.html). Work back from the user's task instead of drawing hairballs (https://cambridge-intelligence.com/how-to-fix-hairballs/, 2019-11-25). Obsidian users find the global graph useless at scale and value the depth-2 local graph (https://forum.obsidian.md/t/whats-the-point-of-the-graph-view-how-are-you-using-it/71316, anecdotal).

### 2.7 Graphs as conversation memory

- **Files beat graph memory.** Letta scored 74.0% on LoCoMo with plain files and four tools, against 68.5% for Mem0's best graph variant (https://www.letta.com/blog/benchmarking-ai-agent-memory, 2025-08-12). In Mem0's own paper, full context (72.90) beat every memory system, and the graph variant helped temporal questions, hurt single-hop and multi-hop, doubled stored memory and raised p95 latency (https://arxiv.org/html/2504.19413v1, 2025-04-28). Mem0's graph is now only a ranking boost, and its relations field is always empty (https://docs.mem0.ai/open-source/features/graph-memory).
- **Vendor memory scores contradict each other.** Third-party write-ups put Zep's LoCoMo score anywhere from 58 to 95 depending on who measured it.
- **Raw turns plus fact keys win.** LongMemEval found that indexing raw turns with extracted facts as extra keys beats storing facts alone (https://arxiv.org/html/2410.10813v2, 2025-03-04).
- **Memory poisoning is real, and derived memories outlive their chats.** MINJA plants records through ordinary queries (https://arxiv.org/abs/2503.03704; over 95% success in secondary write-ups). In Claude's own memory, deleting a chat does not remove the memories generated from it (https://support.claude.com/en/articles/11817273).

The conclusion for Assistant Studio: keep the file-based memory tool. The part of "graph memory" worth building is lineage (feature N3), not a graph.

### 2.8 How much to trust these numbers

- **Pairwise judging is unreliable.** Zeng et al. found LightRAG's reported 66.70% win rate over naive RAG fell to 39.06% under a bias-controlled protocol. Swapping answer order moved win rates by more than 30%, and LightRAG judged against an identical copy of itself split 90/10 (https://arxiv.org/abs/2506.06331). Assistant Studio's pointwise rubric (groundedness, correctness, citation validity, refusal) is the better instrument.
- **Results don't carry across benchmarks.** LightRAG scores 6.6 average F1 in the HippoRAG 2 paper and 58.62 fact accuracy in GraphRAG-Bench.
- **Baselines are weak.** Most comparisons use Wikipedia, news, novels or medical text, with unreranked dense baselines and small readers. No independent benchmark on enterprise policy, HR or IT documents was found.
- **Self-reported figures.** Microsoft's LazyGraphRAG and BenchmarkQED results, Atlassian's "44% more accurate, 48% fewer tokens", Zep's and Mem0's memory scores, and vendor "enterprise GraphRAG" figures are all self-reported.

## 3. Architecture sketch

> **Corrections from the two reviewers (applied below):**
> - **The reranker cancels the graph channel as first designed.** Graph candidates were fused before a cross-encoder that scores (question, passage) only, then cut at rerank_top_n 8 and min_score 0.2 (rag/retrieve.py:265-276; schemas/assistant_config.py:109-110). A bridge passage is by definition unlike the question, so it would be dropped. Offline, the LexicalReranker scores word overlap with the question (tests/lexical_rag.py), so the effect cannot even be shown in fake mode. A policy for graph candidates has to be chosen and measured before anything else (§3.9).
> - **The eval harness measures something weaker than the product.** score_retrieval calls retrieve() once, on current documents, across every source (evals/labels.py:73-74; runner.py:293-318). The agent searches several times per turn, and approved versions see only frozen documents. Offline runs also switch off contextual notes, Voyage and the judge. A go/no-go needs turn-level scoring, frozen documents and the prod stack (§3.11).
> - **"Shared rows hold no content" is false.** `kg_entities.name_norm` is normalised document text. Title Case phrase extraction will capture personal names, so a name filter is required, and orphan entities must be garbage-collected when a source is deleted, not only nightly.
> - **Drift is not "report and drop".** Any Drift returned by manifest.check makes approve and rollback raise version_drifted (services/assistants.py:275-282). A graph drift kind would block approvals and rollbacks, so it needs an explicit decision.
> - **An existing hole comes first.** When content is unchanged, a reindex deletes and rewrites a document with the same id even while a version keeps it, using the draft config's chunking and context settings, and manifest.check only tests that documents are present (rag/ingest.py:180-184, 249-258; manifest.py:318-329). An approved version's chunks can therefore change without drift. Fix this before relying on a graph digest.
> - **Mixed extractors break linking.** Entity ids include the type, and the lexical extractor uses type "term", so sources indexed by different extractors never share entities. Use one extractor per assistant.
> - **Entity ids are tied to the assistant.** They do not move cleanly into a future org library; that migration would need re-keying and re-merging.
> - **The ingest transaction stays open during LLM calls,** and a failure rolls back paid extraction results, so the next retry pays again.
> - **The $0 pricing trap is narrower than the sketch said.** Preflight already fails MODEL_ALIASES pointed outside PINNED_MODELS (preflight.py:327-345). The trap needs someone to pin an id without a price row, so add a test that every pinned id has one.
> - **Scope.** The feature list disagreed with the sketch (embeddings, auto-merge, two tools, entity labels, an org-editable ontology). The sketch's narrower model wins.

### 3.1 The recommended option and why

**Storage: plain `kg_*` tables in the Postgres container already running** (`pgvector/pgvector:pg16`, docker-compose.yml:44, docker-compose.prod.yml:275), managed by SQLAlchemy and Alembic like every other table. Traversal is bounded to 1 or 2 hops and done with joins, or with a Python BFS that also runs on the SQLite test tier.

| | **A. Postgres tables (recommended)** | **B. Apache AGE** | **C. Separate graph DB (Neo4j CE, Memgraph, FalkorDB)** |
|---|---|---|---|
| Operations | Nothing new: same container, same backups. | Custom pgvector+AGE image, `shared_preload_libraries`, and `LOAD 'age'` plus a `search_path` change on every pooled asyncpg connection. Builds tied to PG majors. | A fourth stateful service on the Windows compose stack, with its own backups, health checks and upgrades. |
| Deletion and erasure | FK cascades from chunk, document, source, assistant and org. `sweep_superseded` (manifest.py:488) keeps working. | No FK to `chunks`; every delete path needs explicit graph deletes. | Two systems to keep in sync, and deletes fanned out to both. |
| Permissions and frozen versions | A plain `WHERE` on source and document ids that reuses `readable_ids`. | Cypher property filters; RLS only since 1.7.0. | ACLs copied over; Neo4j CE has no fine-grained security, Memgraph's label permissions are Enterprise. |
| Tests | Runs on the SQLite unit tier; Postgres-only indexes go through `_postgres_only` (models/rag.py:117-130). | Postgres only. | Needs the service in every test run. |
| Licence | PostgreSQL. | Apache 2.0, small contributor base. | GPLv3, BSL or SSPL. |

Option A is the only one where deletion, erasure, frozen-version scoping and group permissions keep working through mechanisms that already exist: cascades, `readable_ids`, the frozen documents set and `visible_blocks`. It adds no service for a two-person team, and 1-2 hops over chunk-entity-chunk is ordinary joins. Reconsider only if builders ask for ad-hoc Cypher, or if measured traversal on real data (say 50k entities and 200k evidence rows, checked with `EXPLAIN (ANALYZE, BUFFERS)`) misses the latency budget.

**What the graph is for: ranking passages, not storing knowledge.** Entities and relations exist only through evidence rows that point at a chunk, document and source, all `ON DELETE CASCADE`. Nothing a model writes is stored except type words from a closed list and spans that are verbatim copies of chunk text. There are no merged entity descriptions and no community summaries. Citations stay chunk-level, so the citation registry, recall, access hiding, export, share links and the eval judge keep working.

### 3.2 Facts from the code that shape the design

1. **Per assistant.** `DataSource.assistant_id` is NOT NULL (models/rag.py:44-46). The graph is per assistant. Keying rows by `data_source_id` helps a future library migration, but entity ids are `uuid5(assistant_id, type, name_norm)`, so a shared library would still need entities re-keyed and re-merged, which is exactly where cross-source leak risk appears.
2. **One current document per source.** See `document_id_for` (rag/ingest.py:110-116). Older copies stay only while a version names them (`kept_documents`, manifest.py:412-440).
3. **Every reindex wipes the graph.** `_drop_previous_index` deletes the document and rewrites it, even when content is unchanged (ingest.py:249-258). Chunk FKs cascade, so graph rows go with them. Anything worth reusing must be loaded before that delete, as `_load_cache` does for context prefixes and vectors (ingest.py:203-231).
4. **Chunk ids include the ordinal** (ingest.py:119-121). A cache keyed by `(ordinal, sha(content))` misses for the rest of a document after one inserted paragraph. Key extraction reuse by `sha(content)` plus the extractor fingerprint.
5. **`rrf_fuse` takes exactly two lists** (retrieve.py:53-69). `RagRetrieval.max_queries` exists, defaults to 3, and nothing uses it (retrieve.py:5; assistant_config.py:111).
6. **Tools are denied by default.** A caps tool missing from `_READ_ONLY_CAPS` is denied as high risk (agent/approvals.py:63-72, 282). Output hiding after revocation matches on `name.endswith(KB_TOOLS)` (services/knowledge_access.py:185, 207).
7. **In Chat, nobody gets a thinner version of an assistant.** An assistant is offered only to people who can read every restricted source its live version uses (knowledge_access.py:80-94; services/listing.py:131-145), and share links refuse partial readers (services/shares.py:201-212). Cross-source leaks inside one assistant can therefore come only from revocation mid-conversation, a version whose sources changed, or a future library. Per-hop filtering is still required, and is cheap.
8. **An empty source list means "all sources".** The search tool sets `allowed = [...] or None` (agent/caps_rag.py:80). That is safe only because `for_turn` turns RAG off instead of passing an empty list (knowledge_access.py:161-167). Graph code must reuse `_scope` (caps_rag.py:148-164), never build its own list.
9. **Sessions outside requests are not org-bound.** Tool-handler and worker sessions, and raw SQL, get no automatic org filter (db/tenancy.py:13-16). Every graph query filters on `org_id` and `assistant_id` explicitly.
10. **Migrations.** The head is `ca03b4c5d6e7` (db/migrations/versions/ca03b4c5d6e7_review_queue.py:22-23). `pg_trgm` is installed only by the docker init script on first cluster init (docker/postgres-init/01-extensions.sql:1-4) and is unused, so a migration that needs it must run `CREATE EXTENSION IF NOT EXISTS pg_trgm` itself, inside the Postgres-only path. SQLite tests enforce foreign keys (db/session.py:44-50).
11. **Haiku 5.5 behaves differently from Haiku 4.5** (Claude API reference, cached 2026-10-06). Adaptive thinking is on by default at effort `medium`, and `thinking: disabled` is accepted only at effort `high` or below. Prefill is not supported, and since 2026-10-21 sampling parameters return a 400 (a grep found none sent in apps/api/app). There is no server-side refusal fallback. Structured outputs cannot be combined with the Citations feature. Reviewer 1 adds that the minimum cacheable prefix is 512 tokens.
12. **Model pricing.** The `haiku` alias resolves to `claude-haiku-4-5` at $1/$5 (agent/models.py:47-52, 133). `claude-haiku-5-5` is in neither `PINNED_MODELS` nor `PRICE_PER_MTOK`, and `price_per_mtok` returns `(0, 0)` for an unknown id (models.py:143-146). Preflight blocks aliases outside the pinned list, so add Haiku 5.5's pin and price row together, plus a test that every pinned id is priced (test_model_aliases.py:53-59 checks only the 5.5 models it names). The comment at models.py:44-46 says Haiku 4.5 "may retire from 2026-10-15", but the API reference cached on 2026-10-06 still lists it as Active. *Unverified*: check its status.

### 3.3 Data model

New package `apps/api/app/rag/kg/` (`extract.py`, `lexical.py`, `resolve.py`, `store.py`, `expand.py`), models in `apps/api/app/models/knowledge_graph.py`, exported from `app/models/__init__.py` (migrations/env.py imports `*`). Use the `kg` prefix: `app/graph/` is the builder canvas, and the MCP memory preset is a different graph.

```
-- KG-1: lexical spike
kg_entities
  id            uuid PK = uuid5(assistant_id, type, name_norm)
  org_id        FK organizations ON DELETE CASCADE
  assistant_id  FK assistants    ON DELETE CASCADE
  type          varchar(40)      -- "term" for the lexical extractor
  name_norm     varchar(200)     -- casefold + NFKC; this IS normalised document text
  UNIQUE (assistant_id, type, name_norm)

kg_mentions                       -- one row per (entity, chunk)
  id, org_id, assistant_id
  data_source_id  FK data_sources ON DELETE CASCADE
  document_id     FK documents    ON DELETE CASCADE
  chunk_id        FK chunks       ON DELETE CASCADE
  entity_id       FK kg_entities  ON DELETE CASCADE
  surface         varchar(200)    -- verbatim substring of chunks.content
  char_start, char_end
  idx (entity_id, document_id), (chunk_id), (data_source_id)

kg_chunk_extractions              -- reuse cache and raw record
  keyed by sha(content) + extractor fingerprint (no ordinal)
  org_id, assistant_id, extractor, status (ok | failed | refused | skipped),
  payload JSON/JSONB, tokens_in, tokens_out

documents.kg_digest varchar(64) NULL  -- hash of sorted (chunk_id, entity_id) pairs

-- KG-2: typed extraction, only if KG-1 wins
kg_relations           id = uuid5(assistant_id, src, type, dst); topology only, no text
kg_relation_evidence   relation_id, chunk_id, document_id, data_source_id (all CASCADE),
                       evidence span from the chunk, weight
kg_aliases             builder-confirmed merges: type, alias_norm -> canonical_norm,
                       created_by, created_at
pg-only GiST gist_trgm_ops on kg_entities.name_norm (_postgres_only)
```

Rules:

- **Every row carries `org_id` and `assistant_id`**, and every query filters on both.
- **Relation evidence implies mentions.** When a relation evidence row is written for a chunk, mentions of both endpoints in that chunk are written too, so a visible relation always has visible endpoints.
- **No model prose is stored.** Only type words from the closed list, plus spans that are verified substrings of `chunks.content`. A citation quotes the document, never a model (ingest.py:437-440; contextualize.py:225-230).
- **Entity rows are not content-free.** `name_norm` is document text. That is why the name filter (§3.4), garbage collection on source delete (§3.6) and the rule that a displayed name always comes from a visible mention (§3.7) exist.
- **In KG-1, co-mention needs no table.** Chunk-to-entity-to-chunk joins over `kg_mentions` give 1-hop neighbours, so typed relations, entity embeddings, trigram matching and aliases all wait for KG-2.
- **Where the KG-1 cache lives is open.** The sketch cascades the cache from chunks and loads it before the delete. A reviewer notes that a failed ingest rolls back paid results (§3.4), which argues for persisting them separately. A separately stored cache would still need deleting with its source. This only matters once a paid extractor exists, because the lexical extractor is free.

**Type lists (KG-2)** live per assistant in `RagConfig.graph`, since there is no library. Suggested entity types: team, system, product, policy, process, form_or_document, vendor, location, role, term. Suggested relation types: owns, part_of, depends_on, replaces, applies_to, approves, requires, defines, located_in, contact_for, references, related_to. Builders can trim the lists. Person is not a type: a named role ("IT owner") is fine, a personal name is not. The relation list is closed, with `related_to` as the fallback, which avoids GraphRAG's 966 edge types per million characters.

### 3.4 Ingest and extraction

**Where it runs.** Inside `ingest_data_source` (ingest.py:366-481), after the sensitivity hold (382-394), chunking (397-399) and context prefixes (425-427), so nothing from a held source reaches a model. Graph rows are written after the chunk upsert (460) and before the commit (469), so they are atomic with their chunks. Chunk ids are known before insert (`chunk_id_for`, 119-121). Progress reports a new `linking` stage, with its label in apps/web/lib/ingest-status.ts.

**One extractor per assistant.** `get_extractor` mirrors `get_contextualizer` (rag/contextualize.py:204-222):

| Extractor | When | Cost |
|---|---|---|
| None | `rag.graph.enabled` is false | none |
| Lexical | `extractor == "lexical"` (the default), or any of `rag_offline`, `agent_driver == "fake"`, `app_env == "test"`, missing key says no to a model | $0, deterministic |
| Model (KG-2) | `extractor == "model"` and none of those checks says no, within budget | budgeted |

Because entity ids include the type, an assistant whose sources were indexed by different extractors gets two graphs that never link. A source over budget should drop to lexical rather than "no graph". The reviewers also say never to mix extractors in one assistant, so how those two rules combine (most likely the whole assistant drops to lexical) needs a decision. Dev and CI always run lexical, so offline graph evals do not predict a model-extracted prod graph.

**The lexical extractor (KG-1).** Candidates are heading breadcrumb terms (chunk metadata, ingest.py:447-449), acronyms, Title Case phrases of 2-5 words, quoted terms, the "X means ..." pattern and the document title. Terms that appear in more than half of a document's chunks are dropped. It must also enforce the no-Person rule, which the reviewers found is otherwise only a label:

- drop surfaces matching org member names (memberships, models/group.py) or a first-name-plus-surname heuristic;
- drop surfaces matching the ID patterns in rag/sensitivity.py:59-72 (Aadhaar, PAN, card numbers) or caught by `strip_secrets` (security/redact.py:118);
- count the drops in the ingest report.

**The model extractor (KG-2, only if KG-1 wins).**

- **Client.** Build it on `app/assist/structured.py`, which already sends `output_config.format`, checks for refusal before parsing and returns Spend, plus `claude_api.cost_usd` (agent/claude_api.py:54-59). Do not copy `HaikuContextualizer`. Calls go through `claude_api.client` so `tests/claude_stub.py` can stub them.
- **Model.** Use a `KG_EXTRACT_MODEL` constant next to `CONTEXTUALIZE_MODEL` (models.py:123), pointed at `claude-haiku-5-5` only after its pin and price row exist. Set effort `low` or turn thinking off, so thinking tokens don't eat the output.
- **Output.** A non-recursive `json_schema` per chunk: entities `[{surface, type}]` and relations `[{src, type, dst, evidence}]`. Asking for sentence indices instead of verbatim quotes cuts output tokens, which cost 5x input, and makes verification trivial. Do not request the Citations feature, because it cannot be combined with structured outputs.
- **Validation in code.** Check that indices are in range, compare enums case-insensitively, require surfaces to be verbatim substrings of the chunk, cap lengths and items per chunk, and apply the same name, ID-pattern and secret filters as the lexical tier.
- **Caching.** Make the instruction and schema prefix at least 512 tokens, or `cache_control` silently does nothing. Batch 8 chunks per call with a semaphore of 5 and isolate failures per batch (the contextualizer's numbers, contextualize.py:46-51).
- **Budget.** Add `ingest_graph_budget_usd` (default $0.50) next to `ingest_context_budget_usd` (config.py:157). Estimate before spending, and gate the context step and extraction together against the tightest org or assistant budget (`budgets.gate(...).tightest`, ingest.py:308-315). Record spend as `UsageEvent(kind=llm, conversation_id=None, user_id=None)` and carry it into `_record_failure` and the CancelledError branch (ingest.py:470-510).
- **The transaction problem.** The document is flushed before context and extraction calls run inside one transaction, under a 3600 s job timeout (config.py:159; worker.py:286). On an exception or cancellation, `_record_failure` rolls everything back, including the paid extraction results, and the next retry pays again. Persist results separately, or use a post-commit `extract_graph_job` that writes only if the document still exists, is current and has the same checksum. The Batch API (50% off) fits only the post-commit route.

**Report.** Add `entities`, `relations`, `reused_extractions`, `extraction_failed`, `extraction_dropped`, `graph_skipped` and `graph_cost_usd` to `IngestReport` (ingest.py:80-95). Mirror them in `IngestReportOut` (schemas/data_source.py:47-61) and the OpenAPI snapshot (tests/test_openapi_snapshot.py), and show them on the Sources page.

### 3.5 Entity resolution

All of it stays within one assistant and one type.

1. **KG-1:** normalise and match exactly on `(assistant_id, type, name_norm)` (casefold, NFKC, collapsed punctuation), plus the acronym rule for "Long Name (LN)". Both are free and deterministic.
2. **KG-2:** apply builder-confirmed aliases from `kg_aliases` at write time.
3. **KG-2:** propose, don't apply. Pairs with `pg_trgm` similarity of 0.6 or more within a type show as "possibly the same" in the Linked terms table (feature G6) for a builder to confirm or split.

There is no auto-merge in v1, no entity embeddings and no Haiku tie-break. A wrong merge redirects every query that crosses it, which is the GragPoison shape. Whether a confirmed merge may touch documents a live version uses, or applies only at the next reindex, is an open question.

### 3.6 Reindex, frozen versions and garbage collection

- **Reindex.** Graph rows cascade away with the chunks. Reusable extraction is loaded before the delete, keyed as in §3.2 item 4. Whether reuse also requires an unchanged document checksum, as context reuse does (ingest.py:291), is open; the sketch suggests not, since extraction looks only at the chunk.
- **Superseded documents** kept for a submitted or approved version keep their chunks and graph rows. `sweep_superseded` deletes them later (manifest.py:472-489), and the cascade takes the graph rows with them.
- **Fix the base first.** Today a reindex of unchanged content rewrites a kept document under the same id with the draft config's settings, and manifest.check only tests presence (ingest.py:180-184, 249-258; manifest.py:318-329). A draft toggle with the graph off, followed by a reindex, would wipe a live version's graph rows without any drift. Put a settings fingerprint into the document id or digest, or issue a new id when settings differ, before relying on `kg_digest`.
- **Frozen versions.** Add `"kg": <digest>` to each document entry in the manifest (`_knowledge`, manifest.py:153-166). At each turn, graph expansion uses only the turn's documents (`Frozen.documents`, or current documents for previews; retrieve.py:182-191).
- **Drift needs a decision.** The sketch proposed `Drift(kind="knowledge_graph")` that drops only the graph contribution. Any drift, though, makes approve and rollback raise `version_drifted` (services/assistants.py:275-282), and `frozen_for`/`apply` would need a new branch (manifest.py:333-406). Choose between "a graph change blocks approval until resubmission" and "graph changes are not drift; the turn silently uses only matching documents".
- **Garbage collection.** Delete entities with no mentions (and, in KG-2, relations with no evidence) in three places: on `data_sources.delete` (data_sources.py:397), at the end of `kg.write`, and in `knowledge_sweep` after `sweep_superseded` (worker.py:220-231, cron at 295). Running it on delete matters because `name_norm` is document text. Otherwise a deleted restricted source's names would persist until the 03:45 sweep.
- **Access changes need no graph code.** Visibility is derived at query time; `set_access` bumps the epoch (data_sources.py:317).

### 3.7 Permissions

For one turn, let D be the turn's documents (frozen or current) and A the narrowed `rag.source_ids`, or None for editors (`readable_ids`, knowledge_access.py:61-77). Then:

- **Visibility.** An entity is visible if at least one of its mentions has `document_id` in D and, unless A is None, `data_source_id` in A. A relation is visible on the same test over its evidence rows.
- **Every hop.** Expansion applies the filter at every hop, not only to the seeds. This is the fix the 2026 pivot-attack paper measured.
- **SQLite-safe filters.** Copy the `if source_ids:` join pattern from pgvector.py:114-117 and use `in_()` rather than `ANY()`, so the unit tier runs it.
- **Names and counts.** A displayed name is a surface from a visible mention, never `name_norm`. Counts are over visible evidence only.
- **Revocation.** Add any graph tool to `KB_TOOLS` (knowledge_access.py:185). Graph citations carry `data_source_id`, so `visible_blocks` drops them. A citation's path (`loc.via`) can name entities from other sources, so `visible_blocks`, the conversation export (services/conversation_export.py:59-63) and share links (services/shares.py:228-230) must strip path steps from sources the reader can no longer read.
- **Size the machinery to the risk.** Because of item 7 in §3.2, the per-hop filter is mostly a no-op in Chat today. Keep the filter and one test: a reader limited to everyone-sources reaches no restricted chunk through expansion. Drop UI built on partial visibility (the "View as" lens, restricted-name hiding in cards) until the org library lands.

### 3.8 Retention and erasure (DPDP)

- **Cascades handle documents.** Graph rows cascade from chunks, documents, sources, assistants and orgs. Conversation retention (`purge`) and `erase_person` (services/retention.py:116-184, 284-370) don't touch knowledge today, and with no Person entities they need no graph step.
- **Excluding Person is the main control, and it must be enforced** by the name filter in §3.4, not just by leaving Person off the type list. A graph with people in it would make the documents an index of "everything the org's documents say about person X", a new personal-data surface that is not erased by query-time filtering. DPDP erasure rights bind from 2027-05-13.
- **No opt-in Person path.** Both reviewers cut the opt-in Person type, its privacy-card disclosure, the `erase_person` extension and `reapply` work. If Person is ever wanted, it needs its own design ("forget a name" by keyed hash, counts only in `Erasure.details`, re-applied after restore).
- **Never feed conversations into this graph.**
- **Audit by id and counts only.** The audit log holds no content (retention.py:29-30).

### 3.9 Retrieval

**Graph channel inside `retrieve()`, as an eval-only experiment first.**

- **Config.** `RagRetrieval` gains `graph_expansion: bool = False`, `graph_top_k: int = 20` (1-100) and `graph_hops: int = 1` (1-2), with a validator that requires `graph.enabled`. Do not expose it in the panel until it wins.
- **Seeds.** The top ~10 chunks of `rrf_fuse(dense, sparse)`. This is vector-seeded expansion, so v1 needs no query-to-entity linking.
- **Expansion.** `kg.expand(session, assistant_id, seeds, documents, source_ids, hops, top_k)` returns ranked chunks. One hop, in shape:

```sql
SELECT m2.chunk_id, m1.entity_id
FROM kg_mentions m1
JOIN kg_mentions m2 ON m2.entity_id = m1.entity_id AND m2.assistant_id = :aid
WHERE m1.assistant_id = :aid AND m1.chunk_id IN (:seeds)
  AND m2.document_id IN (:documents)
  AND (:all_sources OR m2.data_source_id IN (:sources))
  AND m2.chunk_id NOT IN (:seeds)
```

- **Scoring.** A neighbour chunk scores the sum, over shared entities, of `1/log(1+df)`, so common terms such as the company name count for little. Entities above a frequency cap are skipped, each hop halves the score, and each source's share of the list is capped, which limits what a poisoned document can do.
- **Fusion.** A generalised `rrf_fuse(dense, sparse, *extra, rrf_k=...)` that keeps the current two-list signature, so existing tests stay valid.
- **The reranker policy, the central open problem.** Log how many graph-only candidates survive rerank and `min_score`, then compare two policies:
  - (a) a small, capped number of reserved graph slots that bypass `min_score`, each carrying its "found through" path;
  - (b) reranking graph candidates against the question plus the seed passage.

  If almost none survive under either, stop: the channel is inert. If they survive only with a lower `min_score`, measure the single-fact and no-answer regression before going further. Rerank spend on the larger pool is metered automatically through the active Meter (rag/usage.py).
- **Path record.** `RetrievedChunk` (retrieve.py:31-50) gains an optional `via` list of `{from, relation, to, data_source_id}` hops, filled from visible rows only. On the lexical tier, `relation` can only mean "both mention".

**No global or community summaries.** They scored 19% on no-answer questions against 96% for plain RAG. They merge facts across sources, which cannot be filtered afterwards, and they break frozen versions and erasure. GraphRAG's own claim-based evaluation found no significant gain over map-reduce on raw chunks. If "themes across the documents" questions turn out to matter, a later tool can run a bounded query-time map-reduce over permitted chunks and precompute nothing.

**An agent tool, `kb_related`**, is feature G7: conditional, after typed extraction, and contested by one reviewer.

**`max_queries` is contested.** The sketch and the research suggested implementing the unused `max_queries` for query decomposition. One reviewer points out that it would add a model call to every kb_search, duplicating planning the Sonnet main agent already does, and that it does nothing offline. Ship the prompt hint first (G1) and decide on `max_queries` from turn-level results.

### 3.10 Citations

- **Every citation is still a chunk.** The `Citation` dataclass (agent/citations.py:75-100) is unchanged. `_citation` (237-259) adds `loc["via"]` when a chunk came through the graph, and the web `Citation` type (apps/web/lib/api.ts:373-400) gains one optional field.
- **Unchanged:** markers, `resolve`, carry-over and recall, `CitationEvent`, the eval judge (which reads the chunk text, evals/runner.py:192-210) and source-based hiding.
- **Recall drops the path.** `chunks_by_id` (retrieve.py:119-153) reloads the chunk without `via`; the citation stays valid.
- **Re-registration overwrites.** `register()` overwrites `_entries[marker]` (citations.py:153-170), so a chunk found both directly and through the graph keeps whichever `via` was registered last. Define the rule before any graph tool ships. `register()` must stay synchronous for parallel tool calls.
- **A relation is never cited on its own.** The answer cites the evidence passage.

### 3.11 Evals

- **Question types.** Store a `kind` on each case in the existing metadata JSON (EvalCaseIn.metadata, schemas/evals.py:90; EvalCase.meta, models/evals.py:80-81), so no migration is needed. Kinds: single fact, multi-hop bridge, comparison or temporal, entity-centric, themes, unanswerable. Report recall, MRR, nDCG (evals/metrics.py:39-138) and judge scores per kind (aggregate.py).
- **All hops recalled.** Add `all_required`, scored as "all needed sources recalled within k". Use source labels, not chunk ids, because chunk ids change on any edit.
- **Turn-level retrieval.** Score the union of every kb_search hit and citation in the turn, alongside the single-call score.
- **Frozen documents.** Pass the version's frozen documents and narrowed `source_ids` into `score_retrieval`, so approval evidence measures the version being approved.
- **Enough cases.** Today the sample suites hold 10, 5, 3 and 2 cases (apps/api/app/samples/*.json), the fixtures 15 and 12 (evals/fixtures), and every sample question is single-hop. The gate tolerance of 0.02 is sized for about 15 cases (evals/gate.py:20-25). Require about 25 cases per reported kind and print "too few cases" below that.
- **No-answer cases** in the MultiHop-RAG null style, using the existing `expected.refuses` (schemas/evals.py:53). Graph expansion must not lower the refusal score.
- **Graph on and off.** Compare through `score_retrieval` (no LLM tokens), and add per-kind metrics to `WATCHED` (gate.py:28-33) with baselines. Show deltas on the approval card. Do not hard-block `approve()`, which today refuses only on validation errors and drift (services/assistants.py:262-282).
- **The go/no-go run.** Offline mode switches off contextual notes, swaps Voyage for local BGE and a local cross-encoder, and skips the judge (contextualize.py:204-222; rag/embedders/__init__.py:11; rag/rerankers/__init__.py:8; evals/runner.py:350). Measured offline, the graph would be compared against a weakened baseline. The go/no-go must use the prod stack with real Voyage, contextual notes and a real agent, which spends money and needs the user's explicit go-ahead.
- **Extraction audit (KG-2).** Verified evidence spans make the unsupported-edge rate measurable automatically. Add a small judge spot-check on sampled relations.
- **Poisoning and leak tests.** These are pytest fixtures on a test assistant, at both the SQLite/lexical and Postgres tiers, not approval-time evals: seeding a poisoned document into a real assistant would change its manifest. evals/safety.py is a call-row write checker with no seeded-document harness (lines 1-22).
- **Test layout.** The SQLite unit tier covers BFS, filters, GC, digest and drift. Postgres integration tests monkeypatch `app.rag.ingest.get_extractor` as tests/test_rag_ingest_reuse.py patches the embedder. `tests/lexical_rag.py` gains a graph stand-in. Migrations must pass tests/test_migrations.py and tests/test_migrations_postgres.py.

### 3.12 Config and UI

- **Config.** `RagConfig.graph: RagGraph` with `enabled = False`, `extractor = "lexical"`, and (KG-2) `entity_types` and `relation_types`. `AssistantConfig` is `extra="forbid"` (assistant_config.py:25), so every field needs a default. The change is additive, so `schema_version` stays 1. Ingest reads the draft config (ingest.py:180-184).
- **Canvas.** Mirror the fields on `KnowledgeBaseNodeData` (graph/nodes.py:73-77), in `compile` (graph/compile.py:156-176) and in `project` (graph/project.py:208-224), with round-trip tests. There is no new node type, since only one knowledge base node is allowed (graph/validate.py:234-246).
- **Panel.** `KnowledgeBasePanel` (apps/web/components/config/panels.tsx:927-1055), using `nest()` (894-897), gets an Answers toggle, "Link passages that mention the same things", whose hint copies the contextual-retrieval wording (1045-1050). Once the channel wins, the Retrieval group gets "Follow links between passages" and "Links to follow" (1-2).
- **Sources tab.** A term count in `describeSource` (components/sources/SourcesManager.tsx:444-452), the `linking` stage, and a skip reason.
- **"Found through"** in the expanded Sources row, and one line under the kb_search step for builders (feature G5).
- **Linked terms table** instead of a Knowledge map canvas (feature G6).
- **Naming.** The MCP preset is titled "Memory (knowledge graph)" (mcp/presets.py:91), and knowledge and memory share a colour (`--node-memory = var(--node-kb)`). Call this feature "Linked passages" or "Linked terms", give it a distinct glyph, and retitle the preset as a session scratchpad (a one-line change).
- **Design rules.** Knowledge-family petrol lines; glyphs, not new colours, for entity kinds; nothing dashed (dashed means "won't run"); a lit route drawing once as the one signature motion; never the whole graph. `@xyflow/react` ^12.3.5 covers every view proposed here. DESIGN.md's "no new npm dependencies" rule sits under restyle contracts (docs/DESIGN.md:668-684), and nothing here needs a new dependency anyway.

### 3.13 Cost and metering

| Phase | What costs money | Estimate |
|---|---|---|
| KG-0 | The go/no-go run on the prod stack (agent turns, judge, Voyage) | Depends on suite size; needs the user's go-ahead |
| KG-1 | Lexical extraction | $0 |
| KG-1 | Rerank on a larger candidate pool | Metered through the existing Meter (runtime.py:171, 402) |
| KG-2 | Model extraction | Table below |

Rough cost of model extraction per 1,000 pages. This is the sketch's arithmetic, not a measurement. It assumes about 800 tokens per page, 800-token chunks with 15% overlap (about 1,150 chunks in about 145 calls), about 1.0M uncached input tokens plus 0.29M of cached prefix, and about 300 output tokens per chunk.

| Model | List cost | With ~1.35x tokenizer allowance | Batch API |
|---|---|---|---|
| Haiku 5.5 ($0.10/$0.50) | ~$0.28 | ~$0.38 | ~$0.19 |
| Haiku 4.5 ($1/$5) | ~$2.80 | n/a | ~$1.40 |
| Sonnet 5.5 ($2/$10) | ~$5.60 | ~$7.50 | ~$3.70 |

The storage researcher's independent estimate for a lean schema-guided pass on Haiku 5.5 was about $0.40 (batch about $0.20). That is the same order as the contextual chunk notes already paid for. A GraphRAG-style heavy pass costs 8-10x more. Measure with a dry run on real documents, and get the user's go-ahead before any real-API trial.

**Metrics.** `KG_EXPAND_DURATION`, `KG_CANDIDATES` (including how many survive rerank) and `KG_EXTRACT_CALLS{outcome}`, next to `RETRIEVAL_DURATION` (observability/metrics.py). Analytics show counts only, such as answers that used linked passages, with no question text and no people.

### 3.14 Security

- **Poisoning controls.** The graph never bypasses the reranker except through capped reserved slots, if that policy is chosen. Each source's contribution is capped, frequency damping applies, evidence spans are verbatim, "found through" provenance is visible, and nothing auto-merges. Add 2-3 relation-poisoning pytest cases.
- **Injection.** Extraction treats chunk text as data. Structured output plus substring validation means no instructions survive into stored rows, and tool output still passes `flag_injection` (agent/post_tool.py:45-80).
- **Structured leakage.** The per-hop visibility rule, names shown only from visible mentions, and path-step stripping cover it.
- **No MCP exposure.** Do not expose this graph, HippoRAG's MCP server (no authentication on its HTTP server) or LightRAG's API through MCP. That would bypass groups, version pinning, erasure and the approval gate.

## 4. Features

**How verdicts were combined.** Each of the 18 ideas got a verdict from each reviewer (R1 and R2 below): keep, keep with changes, or cut. An idea survives here if at least one reviewer kept it. Where the other reviewer cut it, the narrower version survives and the split is noted. Two survivors (the Person-safe rules and the poisoning guard) are folded into the features they protect. Both reviewers moved five survivors out of graph work entirely, so they are listed separately. Taken together, the original 18 ideas came to about 104-138 working days (reviewer 2's sum), against a plan that only just finished at about 17 weeks.

| Rank | Feature | Verdicts (R1 / R2) | Effort | Condition |
|---|---|---|---|---|
| G1 | Per-type evals and turn-level retrieval scoring | keep* / keep* | 4-5 d | Ships first; no graph code |
| G2 | Linked-passages index (lexical spike) | keep* / keep* | 5-6 d bare, 9-11 d full; model extractor +4-9 d | Only if G1 shows bridge failures |
| G3 | Linked passages in retrieval (eval-only experiment) | keep* / keep* | 4-5 d experiment (+2 d if it wins); R1: 7-9 d | Needs G2 |
| G4 | Acronym expansion | keep* / keep* | 2-3 d | Only if acronym cases fail |
| G5 | "Found through" provenance | keep* / cut | 0.5-2 d | Only if G3 ships |
| G6 | Linked terms table | keep* / cut | 2-5 d | Only if G2 ships |
| G7 | `kb_related` agent tool | keep* / cut | 6-8 d | After typed extraction, if the prompt hint fails |
| N1 | Source owners and review-by dates | keep* / keep* | 3-5 d | None; no graph |
| N2 | Document diff for knowledge changes | cut / keep* | 3-5 d | None; no graph |
| N3 | Memory lineage | keep* / keep* | 3-5 d | After the pilot shows memory use; no graph |
| N4 | Conflict notice | cut / keep* | 0.5 d prompt rule; 5-6 d full | Contested; no graph |
| N5 | Policy-linked actions as source links | cut / keep* | 3-4 d | Deferred until approvals see pilot use; no graph |

\* keep with changes.

### 4.1 Knowledge-graph track

#### G1. Per-type evals and turn-level retrieval scoring (KG-0)

- **Who:** admins and builders.
- **What:**
  - A question type on every eval case, stored in metadata (no migration), with results grouped by type in aggregation, on the approval Scorecard and in the CI gate's watched metrics with baselines.
  - `all_required` scoring over source labels, and a turn-level retrieval score over every kb_search hit and citation in the turn.
  - The version's frozen documents and narrowed sources passed into `score_retrieval`.
  - MultiHop-RAG-style no-answer cases via `expected.refuses`, and a "too few cases" note for any type under about 25 cases.
  - A graph on/off comparison through `score_retrieval` only, with deltas shown on the approval card and no hard approval block.
  - One sentence added to `_KB_PROMPT_CITED` (agent/options.py:172-181): when a result names a system, form or team the question depends on, search for it.
- **Why a graph:** none is needed. This decides whether a graph is worth building. The published evidence says graph value depends on question type (it wins some multi-hop questions and loses single-fact and no-answer ones), and one pooled recall number would hide exactly the trade-off an approver must see.
- **Demo moment:** the approval card's rows light in turn: "Multi-hop questions: recall a to b", "Single-fact questions: no change", "Questions with no answer: still declined, n of n". The admin clicks Approve. Use measured numbers only; the feature list's "0.61 to 0.83" was invented.
- **Effort:** 4-5 days (both reviewers), plus the time to write about 25 cases per type from real or fixture documents. The prompt hint is 0.5 day.
- **Depends on:** nothing. The original listing had it depending on the graph; both reviewers reversed that.
- **Evidence:**
  - Code: EvalLabels has only relevant_sources and relevant_chunk_ids (schemas/evals.py:65-79). score_retrieval runs retrieve() once without frozen documents (evals/labels.py:63-94). The agent searches repeatedly (options.py:172-181; subagents.py:36-46). Suite sizes, tolerance and offline effects are in §3.11.
  - Research: Han et al. (NQ 64.78 vs 54.48; null queries 96.01% vs 19.27%); GraphRAG-Bench (fact retrieval 60.92 vs 49.29); "Do We Still Need GraphRAG?" (agentic search narrows the gap); Zeng et al. (keep the pointwise rubric).
- **Reviewers' changes folded in:** dropped `relevant_entities` and `relevant_paths` labels (builders can't write entity ids, and the ids change with the extractor). Dropped the hard approval block. Added turn-level scoring, the frozen-documents fix, the minimum case count, and a prod-stack go/no-go that needs the user's spend approval. `max_queries` moved to an open question (§3.9).

#### G2. Linked-passages index

- **Who:** platform and builders.
- **What:** an opt-in ingest step, off by default, that records which chunks mention which terms.
  - **KG-1 spike:** keys-only `kg_entities`, `kg_mentions`, the extraction cache and `documents.kg_digest`, built by the free lexical extractor. Resolution is exact match plus the "Long Name (LN)" acronym rule, with the person-name, ID-pattern and secret filters described in §3.4.
  - **Hygiene:** extraction reuse keyed by content hash plus extractor fingerprint, and orphan GC on source delete, after `kg.write` and in `knowledge_sweep`.
  - **Visibility:** ingest report fields and the `linking` progress stage, behind one toggle on the knowledge base node.
  - **KG-2, only if KG-1 wins:** the Haiku 5.5 model extractor built on `app/assist/structured.py`, typed relations with evidence, per-assistant type lists, builder-confirmed aliases, the budget gate with lexical fallback, and one extractor per assistant.
- **Why a graph:** every other graph feature needs entity identity that holds across chunks and documents, with provenance for each mention. Hybrid search has no link between two passages that share no words. Per-mention provenance with cascades also makes deletion and frozen versions mechanical. Caveat: the lexical tier gives untyped co-mention, which GraphRAG's own docs call "quite a bit noisier".
- **Demo moment:** a builder turns on "Link passages that mention the same things". On Sources, the row ticks "Linking: 120 of 340", then settles on "File, 1.2 MB, 3 documents, 214 terms", with no spend.
- **Effort:**
  - Lexical spike alone: 5-6 days (R2: models and migration 2, extractor and name filter 2, ingest wiring and GC 1-2).
  - Lexical with the manifest digest and drift work, the OpenAPI snapshot, panel and compile/project round-trip tests and phase-end mutation checks: 9-11 days (R1).
  - The Person-safe rules: 1-2 days, inside either figure.
  - Model extractor: 4-5 (R2) to 7-9 days (R1), only if the spike wins.
- **Depends on:** G1 showing bridge failures with the real agent loop; the reindex fix in §3.6 before `kg_digest` drift is relied on.
- **Evidence:**
  - Code: the hook points are ingest.py:366-469 (after the hold at 382-394, write after 460, before 469). Patterns to copy: `_drop_previous_index` and `_load_cache` (203-270), the cost template (`_context_prefixes` 273-327, `_record_failure` 491-510), the four-way offline gate (contextualize.py:204-222) and `_postgres_only` (models/rag.py:117-130).
  - Research: LightRAG moved to plain tables; Kuzu archived; AGE needs a custom image; GraphRAG merges only on exact title, and its extractor scored 47.8% on MINE; structured outputs can't be combined with Citations.
- **Reviewers' changes folded in:** split into a lexical spike and a model phase. Dropped entity embeddings, an aliases column, canonical names, vector or Haiku auto-merge, the "org-editable ontology" (there is no org library), typed relations in the spike, and the opt-in Person path. Added the name filter, the cache key without ordinal, GC on delete, `CREATE EXTENSION IF NOT EXISTS pg_trgm` in the migration once trigram matching arrives, and lexical as the over-budget fallback.

#### G3. Linked passages in retrieval

- **Who:** employees (answers) and builders (settings).
- **What:** a third ranked list inside `retrieve()`, as described in §3.9, run first as an eval-only flag on `RagRetrieval` that is not shown in the panel.
  - Seeds come from the existing dense and sparse search, expansion is 1 hop over `kg_mentions` with the documents and sources filter at every hop, and the result is fused with a generalised `rrf_fuse` that keeps its two-list signature.
  - Log how many graph-only candidates survive rerank and `min_score`, and compare the reserved-slots and rerank-with-seed policies.
  - Add the per-hop leak test and 2-3 relation-poisoning pytest cases.
  - If it wins on turn-level, per-type evals on the prod stack, expose it through the panel and the compile/project round trip.
- **Why a graph:** a bridge passage, such as a form that names the system a policy only refers to, shares no terms and no embedding neighbourhood with the question. Only an entity link reaches it. Ranking passages over a graph (HippoRAG 2 style) is the one graph design that beat strong dense recall while still returning passages. The reviewers' objection is that this same property makes the reranker drop the passage, so the channel may be inert.
- **Demo moment:** an employee asks "What do I need for a refund after 30 days, and who processes it?". The answer cites [1] a refund policy and [2] a returns form that never says "refund". These documents don't exist yet, so a demo corpus must be written first.
- **Effort:** 4-5 days for the experiment (R2: expansion SQL, N-list RRF, survival logging, on/off run), plus 2 days for config, compile and project if it wins. R1 estimates 7-9 days for the whole feature. Poisoning and leak tests take 1-3 days.
- **Depends on:** G1, G2.
- **Evidence:**
  - Code: `rrf_fuse` (retrieve.py:53-69); `_retrieve` (235-277); frozen and current document scoping (156-191); `RagRetrieval` (assistant_config.py:104-120); the source join (pgvector.py:114-117).
  - Research: HippoRAG 2 recall@5 78.2 vs 73.4, over a dense baseline with no reranker; HippoRAG 2 lost on NQ (61.03 vs 64.78) and on no-answer questions (85.71% vs 96.01%); domain studies found graph gains "marginal" next to a cross-encoder; the pivot-attack paper's per-hop fix.
- **Reviewers' changes folded in:** an explicit reranker policy, measured; eval-only first; a stop rule if candidates don't survive; the per-source cap and df damping; `in_()` rather than `ANY()`; the poisoning guard reduced to pytest cases. The "found through" display moves into the existing Sources row (G5) instead of a new chip animation.

#### G4. Acronym expansion

- **Who:** employees.
- **What:** add acronym cases to G1 first. Only if they fail, capture "Long Name (LN)" and "X means ..." definitions deterministically at ingest into a per-assistant table that cascades from chunks, and use it to expand the sparse query. Merge and split controls live in the Linked terms table (G6).
- **Why a graph:** barely. It is cross-document entity resolution in its narrowest form, and reviewer 2 notes it needs no graph and no model. Contextual notes resolve references only within one document (contextualize.py:56-64), and full-text search cannot link an acronym to its expansion. Dense retrieval already handles paraphrase: the retrieval_support_v1 fixture was built so that "get my money back" finds "refund". So the gain is limited to internal acronyms and is unmeasured.
- **Demo moment:** an employee asks how to "raise an RMA" and the answer cites a page that only ever says "Return merchandise authorisation".
- **Effort:** 2-3 days (both reviewers).
- **Depends on:** G1's acronym cases failing. It can reuse G2's ingest hook, or ship alone.
- **Evidence:** the sparse leg and tsv are in pgvector.py:89-92, which indexes the context prefix with the content. Rovo ships inline definitions. KGGen's clustering merges variants. Haiku's accuracy on internal acronyms is an open question.
- **Reviewers' changes folded in:** dropped the employee term chips and definition cards, and the separate merge log.

#### G5. "Found through" provenance

- **Who:** employees (Sources row) and builders (tool step).
- **What:**
  - When a cited chunk came through the graph, its citation carries `loc.via`, built from visible rows only.
  - Employees see a short vertical strip in the expanded Sources row, built from the RunTrace `RouteStrip` markup (components/chat/RunTrace.tsx:277-314).
  - Builders see one line under the relevant kb_search result in ToolCallCard.
  - `visible_blocks`, export and share links strip path steps from unreadable sources.
  - On the lexical tier the strip can only say that two passages mention the same term. Typed words such as "applies to" need KG-2.
- **Why a graph:** a hop is the only explanation for why a document with none of the question's words was cited. No study shows path explanations raise trust, so treat the value as a hypothesis to test in the feedback loop.
- **Demo moment:** under citation [2], the strip draws once, one stop at a time: "Refund policy", "mentions Returns system", "Returns form".
- **Effort:** 0.5-2 days.
- **Depends on:** G3 shipping.
- **Evidence:** a hop inside `retrieve()` is not a tool call, so it can't become a timed Run details step (services/trace.py:1-15; graph/trace_nodes.py:35-41). Each run already records the manifest hash (manifest.py:25-28). Run details are builder-only (ChatThread.tsx:877-878). FalkorDB and Neo4j Graph Builder are the only vendor precedents.
- **Reviewers' split:** R1 kept it as a route rendered from `loc.via`, next to "Found through", in the tool-and-citations phase (1.5-2 days). R2 cut the Run details version and allowed one line in ToolCallCard (0.5-1 day) if the channel ships. Both dropped per-hop timing, separate hop steps, the per-run fingerprint figure and the dependency on an agent tool.

#### G6. Linked terms table

- **Who:** builders.
- **What:** a list-first table on the Sources tab.
  - Search, kind, mention and source counts, and sample verbatim evidence.
  - Orphan terms.
  - `pg_trgm` "possibly the same" pairs to Confirm or Split; confirmed pairs go to `kg_aliases`.
  - It is a list, so it is keyboard- and screen-reader-friendly by default.

  Build the Knowledge map canvas only if builders ask for it.
- **Why a graph:** this is a view of the graph itself, and the only way for builders to audit what extraction produced (bad merges, junk terms) before turning the retrieval channel on.
- **Demo moment:** the builder searches "RMA". Two rows, "RMA" and "Return merchandise authorisation", are marked possibly the same, each with a verbatim line from its source. One click on Confirm, and the pair becomes one row.
- **Effort:** 2 days (R2) to 4-5 days (R1).
- **Depends on:** G2 shipping (R1 says after typed extraction, since a merge UI is not worth building on lexical terms alone).
- **Evidence:** a new canvas node kind would touch Canvas `nodeTypes` (Canvas.tsx:36) and `NODE_FAMILY` (line-bullet.tsx:90-103), which the builder canvas contracts depend on. Viva Topics was retired over curation burden. Obsidian users use global graphs mainly for orphan checks. Cambridge Intelligence advises against hairballs.
- **Reviewers' split:** R1 kept it as this table. R2 cut the map tab but proposed the same plain table. Both dropped the canvas, the EntityNode, the Traffic overlay and the "View as" lens.

#### G7. `kb_related` agent tool

- **Who:** employees, through the agent.
- **What:** one read-only tool, `{topic, hops?: 1|2, source_ids?}`.
  - It links the topic to entities with visible mentions, falling back to entities in `retrieve(topic)` hits, and returns at most 8 neighbours per entity and 25 relations.
  - Each relation's best visible evidence chunk is registered with `via`, so facts get ordinary [n] markers, and output stays under the 8,000-character stored preview.
  - It needs the nine-place wiring list from the sketch: system prompt section, `_READ_ONLY_CAPS`, scope `_KB`, `RETRIEVAL_TOOLS`, trace node `_CAPS`, chat_view `LABELS`, tool-label.ts entries, `KB_TOOLS`, and a fake-driver `related:` trigger.
  - The re-registration rule in §3.10 must be defined first.
- **Why a graph:** "which team owns the system the refund policy depends on" is a path query. It means something only over typed relations, not co-mention.
- **Demo moment:** the chat step gutter shows "Looked up what Refund policy connects to", then the answer arrives with two citations.
- **Effort:** 6-8 days.
- **Depends on:** G2 with typed extraction, and G1 showing that the prompt hint is not enough on turn-level bridge cases.
- **Evidence:** caps_rag.py:72-164; options.py:131-133; approvals.py:63-72, 282; subagents.py:46; knowledge_access.py:185, 207; citations.py:153-170; driver.py:352-403; tool output capped at 50k characters (post_tool.py:32). "Do We Still Need GraphRAG?" found agentic search narrows the gap.
- **Reviewers' split:** R1 kept it as one tool (not two), after typed extraction and only on eval evidence. R2 cut it: entity linking needs the bridge name to appear in a passage, so the first kb_search already shows it. Markers continue across searches (caps_rag.py:61-68), and the main model is Sonnet 5.5, not a small reader. R2's replacement is the 0.5-day prompt hint in G1, with a graph tool revisited only if turn-level bridge recall stays low.

### 4.2 Non-graph work the review turned up

Both reviewers concluded these deliver what the graph features promised, without a graph. They can ship on their own schedule.

#### N1. Source owners and review-by dates

- **Who:** employees and builders.
- **What:** add an owner (a group or member) and a review-by date to DataSource; neither exists today (models/rag.py:41-86). Show "Owned by ..., reviewed ..." on the Sources row and on the citation's source line, and light an ochre lamp on sources past their review-by date. This is already planned in docs/research/opportunities.md:147.
- **Why a graph:** none. Chunk to source to owner is one join on `data_source_id`, which every citation carries. Deriving an entity's owner through the graph depends on noisy extraction.
- **Demo moment:** a citation's source line reads "Owned by Logistics, reviewed 3 Oct", and a source past due shows its lamp on the Sources tab.
- **Effort:** 3-4 days (R1) to 4-5 days (R2).
- **Open point, hand-off routing:** R2 would route "Talk to a person" to the owner of the top cited source. R1 warns that the hand-off goes to the single contact email approved with the version (assistant_config.py:333-349; services/handoffs.py:1-30), so re-routing would change who is told without re-approval (decision D16). Decide before building that part.
- **Evidence:** Glean's verification is manual (owner badge, request verification; https://docs.glean.com/user-guide/knowledge/verification/how-verification-works). Microsoft's inferred-versus-confirmed skills show why declared ownership is safer under DPDP.

#### N2. Document diff for knowledge changes

- **Who:** admins and builders.
- **What:**
  - A chunk-level text diff between the live version's frozen documents and the submitted version's, shown in VersionHistory and on the approval card with the existing Added/Removed/Changed grammar (graph-diff.ts; VersionHistory.tsx:731-768). Chunks are matched by content hash and the rest diffed.
  - A blast-radius note built from the manifest and eval labels: which versions name a source and which eval cases cite it.
- **Why a graph:** none. Superseded copies and their chunks are kept for submitted and approved versions (manifest.py:412-440), so both texts are in the database. A graph diff would miss "30 days to 14 days": the lexical tier extracts no values, and the model tier misses about a third of answer entities. Delete is already refused while a live or submitted version uses a source (data_sources.py:365-398).
- **Demo moment:** a reindexed 40-page handbook shows as one changed passage on the approval card, with its old and new sentences, instead of one opaque "document changed" line.
- **Effort:** 3-4 days (R1) to 4-5 days (R2).
- **Reviewers' split:** R1 cut the graph version and proposed this diff; R2 kept the idea as this diff.

#### N3. Memory lineage

- **Who:** employees and the platform.
- **What:**
  - Record `conversation_id` and `tool_call_id` for each memory write in `memory_file_versions`, covered by `purge`, `erase_person` and `reapply`.
  - Offer "also forget notes learned here" on the conversation erase and retention path. Deleting a conversation only hides it (retention.py:3-4), so the hook belongs on erasure.
  - Add a "Saved a note" chip with undo, and an assistant setting that refuses memory writes in turns that consumed untrusted tool output.
  - Retitle the MCP memory preset as a session scratchpad.
- **Why a graph:** not a knowledge graph. It is a small provenance link, from a note to the conversation that taught it, that lets deletion follow derived facts. Today MemoryFile has no provenance and is overwritten in place (models/memory.py:23-40), and `user:` notes are removed only on person erasure (retention.py:261-271).
- **Demo moment:** an employee erases a conversation, and the confirm dialog lists "Also forget: Prefers courier pickup (learned here)".
- **Effort:** 3-4 days (R2) to 4-5 days (R1).
- **Depends on:** nothing in the graph track. R2 suggests scheduling it after the pilot shows the memory tool is used: it defaults to off (assistant_config.py:320) and is forced off with restricted knowledge (knowledge_access.py:168-169).
- **Reviewers' changes folded in:** moved out of the KG programme. Dropped `valid_from`/`superseded_by` (keep-everything history conflicts with erasure) and general rollback. The versions table must itself be covered by erasure.
- **Evidence:** Letta 74% vs Mem0 graph 68.5%. In Claude's memory, deleting a chat leaves its memories. MINJA memory injection.

#### N4. Conflict notice (contested)

- **Who:** builders and admins.
- **What, in R2's version:**
  - A system-prompt rule: if passages disagree on a fact, say so and cite both (0.5 day).
  - Optionally, a post-ingest arq job that pairs each new chunk with its nearest chunks from the assistant's other current sources, and asks Haiku, under the ingest budget gate, whether they state conflicting values, with verbatim quotes.
  - A lamp and a card that hands off to CaseForm (ReviewQueue.tsx:227-357).
- **Why a graph:** none. The model already sees both clauses, and Bloomfire and Leena AI detect conflicts at chunk level.
- **Demo moment:** the answer says "Two sources disagree", citing a travel policy and a finance FAQ side by side.
- **Effort:** 0.5 day for the prompt rule; 5-6 days for the full job, lamp and card.
- **Reviewers' split:** R2 kept it as non-graph work. R1 cut it, for three reasons. "Common audience" is almost always true inside one assistant. The live answer cannot change when a builder picks a winner, because changing knowledge needs a new approved version. Value normalisation would raise false positives. R1 suggested shipping N1 plus adversarial eval cases built from the deliberately conflicting fixture testdata/manual/docs/shipping-faq.docx instead. The prompt rule and those eval cases are cheap; the pair-and-judge job spends real money and needs the user's go-ahead.

#### N5. Policy-linked actions as source links (deferred)

- **Who:** admins and approvers.
- **What:** a builder links a declared action to a source plus an optional section heading (chunk breadcrumb, ingest.py:447-449). The approver's DecisionCard shows the best-matching passage from that source with a citation, and drift is flagged when that source's frozen document differs from the live version's.
- **Why a graph:** none. A DataSource id survives reindex. Entity anchors do not, once the extractor or resolution changes.
- **Demo moment:** under a refund request's amount, the approver sees the governing clause, cited.
- **Effort:** 3-4 days, deferred until approvals see real pilot use.
- **Reviewers' split:** R1 cut it but named this same non-graph link as the alternative. R2 kept it as this, deferred. Nothing surveyed (Glean, Rovo, Gemini, RAGFlow, LightRAG) links governed actions to policy text, which fits "approve on evidence" (opportunities.md:60).

### 4.3 Cut ideas

- **Connected-to citation card** (both cut). It needs a new popover primitive and a hover-time neighbourhood API, and on lexical terms it would mostly show noise. The Sources row already shows source, breadcrumb and passage.
- **"View as" permission lens** (both cut). There is no org library, and Chat already requires reading every source, so the per-hop filter makes it true by construction. It is replaced by one unit test.
- **Coverage gaps in review** (both cut). LLM-built graphs miss about a third of answer entities, so a "missing relation" would usually be an extraction miss shown as a content gap. A small non-graph tweak survives: pre-fill CaseForm's relevant_sources from the answer's cited sources (0.5-1 day).
- **Database schema map** (both cut). An FK diagram is not a document graph, and the FK data is already cached (services/db_connections.py:491-503). If builders ask, list the schema in DatabasesManager (1-2 days).
- **Knowledge map canvas** (replaced by the G6 table). Too costly for builders only, and the research is against global graph views.
- **Knowledge change impact as a graph diff** (replaced by N2). Relations store no values, so a text diff is better.
- **Conflict lamp on extracted attributes** (graph version cut by both). The design stores no attribute values; N4 is the non-graph remainder.
- **Owner derived through the graph, and hand-off re-routing by entity** (cut). Owners are declared per source in N1.
- **Policy-linked actions on entity anchors** (cut). Entity anchors are less stable than a source id; N5 is the remainder.
- **Standalone poisoning guard** (reach scoring, edge lamps; cut). The cases fold into G3 as pytest fixtures.
- **Opt-in Person entities and graph erasure machinery** (cut). The exclusion folds into G2.
- **Employee glossary chips and definition cards** (cut). They need answer scanning and a new UI for unproven value, and Rovo already ships them.
- **Answer route as timed Run details steps** (cut). Hops inside `retrieve()` are not tool calls; G5 is the remainder.
- **Global or community summaries** (rejected in the sketch). They scored 19% against 96% on no-answer questions and break permissions, frozen versions and erasure.
- **Graph-backed conversation memory** such as Graphiti or Mem0 (rejected). Files scored better, and Graphiti needs Neo4j, FalkorDB or Neptune.
- **Apache AGE or a separate graph database** (rejected). See §3.1.
- **Exposing the graph through MCP** (rejected). It would bypass groups, version pinning, erasure and approvals.

## 5. Brag-video angle

The strongest story is not "we added a knowledge graph". It is "we tested whether a graph helps, approved it on evidence, and every linked passage still cites the document". That story holds even if KG-0 says no: an approval card showing the graph left off because it lost on single-fact questions is the same governance message. Keep the film at 20-60 seconds; Wistia reports 52% average engagement for videos under 60 s (https://wistia.com/blog/optimal-video-length, 2025-07-01).

**Before filming:**

- **The documents don't exist yet.** The refund policy, returns form, returns system and logistics team used below appear in no sample or fixture. testdata/manual has a 791-byte refund policy, a synthetic agreement, a log and the conflicting shipping-faq.docx. Write a small fictional company corpus for the film, as the enterprise research suggested.
- **The bridge answer must be real.** Offline, the LexicalReranker scores word overlap with the question, so a bridge passage would score near zero in fake mode. Moment 1 needs the prod stack, which means real spend and the user's go-ahead.
- **Approval-card numbers must be measured,** with enough cases per type to mean something.
- **Line-diagram rules apply.** Ink main line with numbered stops; knowledge-family petrol for linked passages; a lit route drawing once (600 ms) as the one signature motion; line-unlit grey for what wasn't used; lamps only for state; the yellow marker only for "you are here"; glyphs, not new colours, for kinds of term; nothing dashed; at most 5 neighbours on screen, never the full graph.
- **Copy rules apply.** Sentence case, no arrows or middle dots in on-screen text, and no transit puns.

**The moments, strongest first:**

1. **The bridge answer, "found through" (G3 + G5).** An employee asks "What do I need for a refund after 30 days, and who processes it?". The petrol step bullet reads "Searched the knowledge base". The answer arrives with chips [1] and [2], and [2] is a returns form that never says "refund". Click [2]: the Sources row opens and a short vertical strip draws once down a petrol line, one stop at a time: "Refund policy", "mentions Returns system", "Returns form". Hold on the yellow marker at the cited passage. With typed extraction (KG-2), the middle stop can read "applies to".
2. **Approved on evidence (G1).** The admin's approval card. Three ruled rows draw in under the Scorecard: "Multi-hop questions: recall a to b", "Single-fact questions: no change", "Questions with no answer: still declined, n of n". A green lamp lights beside each and the admin clicks Approve. This is the shot no competitor has: RAGFlow and LightRAG have graphs with no approval around them, and the commercial products gate graphs behind expensive tiers.
3. **Linking at $0 (G2).** On the Knowledge base panel the builder turns on "Link passages that mention the same things"; the hint reads that it is free by keyword. Cut to Sources: the row's status pulses "Linking: 120 of 340", then settles on "File, 1.2 MB, 3 documents, 214 terms". The cost line on the report stays at zero.
4. **Confirm a pair (G6), optional.** In the Linked terms table the builder types "RMA". Two rows, "RMA" and "Return merchandise authorisation", are marked possibly the same, each with a verbatim line from its source. Confirm, and they become one row.

**Optional opener.** The landing RouteHero already sends marker pulses down the knowledge line (components/landing/RouteHero.tsx, Pulse at 279-291). Extend the pulse so that after reaching the refund policy it hops across one link to a second document before the cited answer appears. The animation must stay still under reduced motion.

## 6. Phased plan

**Status, 28 October 2026.**

- **Pre-work is done.**
  - The reindex hole is fixed: chunking settings are part of a document's identity, so an approved version keeps its copy.
  - Haiku 5.5 is pinned and priced, and a test checks that every pinned id has a price and a fallback. Prompts over 100,000 tokens cost five times as much on Haiku 5.5. That isn't priced yet, because the CLI reports a turn's tokens summed across its requests.
  - Haiku 4.5 is still active. Its retirement date is "not sooner than 15 October 2026", and no deprecation has been announced.
- **KG-0's code is done.**
  - Question kinds live in case metadata as `question_kind`. Plain `kind` was already a free author tag.
  - Each kind gets its own row on the run, on the approval scorecard and in the gate. The gate compares a kind only when both runs have 25 or more cases of it.
  - `all_required` is reported as "found every source".
  - Answer-level retrieval re-runs each kb_search with the agent's own arguments, because a stored tool result is cut at 8,000 characters.
  - Retrieval is now scored against the version's frozen documents and sources.
  - The follow-up search hint is in both knowledge base prompts.
  - The sample suites' knowledge questions are tagged as single fact.
- **The go/no-go run, 28 October 2026.**
  - **Setup:** the demo corpus (`testdata/fernhollow-demo`: 16 documents, 150 cases, 25 per kind), run once on the prod stack.
    - Sonnet 5.5 at medium effort with contextual notes, Voyage embeddings and rerank, and the follow-up hint; `rerank_top_n` 8.
    - The Opus 5.5 judge at medium effort.
    - Cost $6.77.

    | Kind | Passed | Recall, one search | All found, one search | All found, answer's searches | Searches per answer | Correct | Grounded |
    |---|---|---|---|---|---|---|---|
    | Single fact | 76% | 1.00 | 100% | 100% | 1.0 | 4.84 | 4.04 |
    | Multi-hop | 60% | 1.00 | 100% | 100% | 1.6 | 4.44 | 3.36 |
    | Comparison or time | 72% | 1.00 | 100% | 100% | 1.8 | 4.76 | 3.76 |
    | About one thing | 40% | 1.00 | 100% | 100% | 1.2 | 4.20 | 2.60 |
    | Themes | 44% | 1.00 | 100% | 96% | 1.8 | 4.28 | 2.80 |
    | No answer | 84% | | | | | 4.68 | 4.00 |

  - **Verdict: no-go for KG-1 on this evidence.** The exit criterion was "continue only if multi-hop or bridge questions still fail materially at turn level". They don't: every multi-hop answer found both of its documents.
  - **Caveat: a ceiling.** With 16 short documents and 8 passages per search, one search returns a large share of the corpus, so retrieval can hardly miss. The run shows retrieval isn't the bottleneck at this size. It doesn't show it won't be on a large corpus.
  - **The failures came from a judge bug, not the answers.**
    - Every failed case failed on the judge's groundedness and citation scores, while correctness stayed at 4.2 to 4.8.
    - The judge showed each cited passage cut to its first 1,200 characters (`PASSAGE_CHARS`). An 800-token chunk runs to about 3,200 characters, so a correctly cited fact past the cut read as invented.
    - Fixed the same day: the judge now sees each passage whole, up to 20,000 characters, and is told when a passage was cut.
    - The 50 "about one thing" and themes cases were re-run with the fix, at a cost of $2.66:

      | Kind | Passed before → after | Grounded before → after | Correct before → after |
      |---|---|---|---|
      | About one thing | 40% → 100% | 2.60 → 4.76 | 4.20 → 4.92 |
      | Themes | 44% → 100% | 2.80 → 4.88 | 4.28 → 4.88 |

      No judge score was below 3. The first run's numbers for the other kinds were deflated by the same bug.
    - Every judged eval run before 28 October 2026 under-scored answers whose cited chunks ran past 1,200 characters.
  - **The other 100 cases**, re-run with the fixed judge ($4.07): single fact, multi-hop, comparison and no answer all passed 100%. Groundedness was 4.44 to 5.00 and correctness 4.76 to 5.00. All 150 cases now pass. The demo spend in total was $13.50.
- **Still open:**
  - a retrieval test that can fail: a corpus large enough that 8 passages are a small share, or the same corpus scored at `rerank_top_n` 2 or 3;
  - the graph on/off comparison, which waits for a graph.

Effort is in working days for one developer using Claude Code. Each phase is implemented whole, then checked once at the end with pytest, mutation checks and check.ps1. Dev stays on `AGENT_DRIVER=fake` and `RAG_OFFLINE=1`, and every real-API run needs the user's go-ahead first.

| Phase | Scope | Effort | Exit criterion |
|---|---|---|---|
| **Pre-work** (independent of the graph) | Pin Haiku 5.5 and add its price row, plus a test that every pinned id is priced; confirm Haiku 4.5's status; fix the reindex hole (a settings fingerprint in the document id or digest, §3.6) | Not estimated by the reviewers; the pin and test are small | Tests pass; an approved version's chunks cannot change without drift |
| **KG-0 Measure** | G1: question types, per-type reporting, `all_required`, turn-level scoring, frozen-documents fix, no-answer cases, about 25 cases per type, the kb_search follow-up hint, acronym cases. Go/no-go run on the prod stack | 4-5 d plus case writing | Continue only if multi-hop or bridge questions still fail materially at turn level after the hint |
| **KG-1 Spike and experiment** | G2 lexical spike (with Person-safe rules and GC on delete); G3 as an eval-only flag with survival logging and both reranker policies; per-hop leak test; 2-3 poisoning cases; G4 if acronym cases failed | 10.5-12.5 d (R2's scope) to about 18-23 d (R1's) | Graph-only candidates survive rerank under a chosen policy; turn-level multi-hop recall rises; no single-fact or no-answer regression; measured on the prod stack |
| **KG-2 Ship and type** (only if KG-1 wins) | Panel and compile/project round trip; G5; manifest digest and the drift decision; model extractor on Haiku 5.5 with relations, evidence, budget gate and extraction audit; G6 | About 2-4 weeks | The audit shows few unsupported edges; per-type evals beat KG-1 |
| **KG-3 Agent tool** (only if needed) | G7 with its wiring and the re-registration rule | 6-8 d | The prompt hint left turn-level bridge recall low; offline end-to-end tests pass; revocation tests hide paths |
| **Separate tracks** (any time, no graph) | N1 owners and review-by (3-5 d); N2 document diff (3-5 d); N3 memory lineage after the pilot shows memory use (3-5 d); N4 prompt rule (0.5 d), full job contested (5-6 d); N5 deferred (3-4 d); retitle the MCP preset (trivial); CaseForm pre-fill (0.5-1 d) | | |

**Totals.** These are sums of the reviewers' estimates. KG-0 plus KG-1 is the go/no-go point: about 3 to 5.5 weeks, depending on whose scope you take. Everything in the graph track after that is another 3-6 weeks, and only on evidence. For comparison, the sketch estimated 6-8 weeks for all graph phases, and the original 18 ideas came to 21-28 weeks.

### Open questions

1. **What share of real employee questions are multi-hop, comparison or themes questions?** That needs real questions tagged by type, and the review queue can supply some.
2. **Does the current agent loop** (several kb_search calls, Voyage rerank, contextual notes) already answer bridge questions on the team's own documents?
3. **Which reranker policy for graph candidates:** capped reserved slots that bypass `min_score`, or reranking against the question plus the seed passage?
4. **Is a graph change drift?** Should it block approval and rollback until resubmission, or should turns silently use only matching documents?
5. **Should Person entities stay excluded permanently,** or is a "forget a name" design worth doing before 2027-05-13?
6. **Should extraction reuse require an unchanged document checksum,** as context reuse does (ingest.py:291)?
7. **How do "one extractor per assistant" and "lexical as the over-budget fallback" combine?** Does one source over budget drop the whole assistant to lexical?
8. **Where does the paid extraction cache live,** so a failed ingest does not lose it, while still being deleted with its source?
9. **May a builder-confirmed merge touch documents a live version uses** (shown as drift, then re-approved), or only apply at the next reindex?
10. **Should `max_queries` query decomposition be built** at all, given the extra model call per search and no offline effect?
11. **Should hand-offs go to a source's owner** (N1), given the hand-off contact is part of the approved version?
12. **How good is Haiku 5.5 at extraction on internal jargon and acronyms?** No published audit gives an unsupported-edge rate; a small sampled audit is needed.
13. **When the org library lands,** how are entity ids re-keyed and re-merged across assistants without cross-source leaks?
14. **How much spend is approved for the KG-0 go/no-go run,** and for any KG-2 extraction trial?

### Risks

- **The channel is inert.** The reranker drops bridge passages, so the graph adds cost and nothing else. *Mitigation:* survival logging and the stop rule in G3.
- **Offline numbers mislead.** The fake and offline stack lacks contextual notes, Voyage and the judge, which inflates graph gains. *Mitigation:* the go/no-go runs on the prod stack, with approval.
- **Tiny suites produce noise.** One to three cases per type cannot show a real delta. *Mitigation:* about 25 cases per type and a "too few cases" label.
- **The corpus is too small for a graph,** and demos would be staged. *Mitigation:* measure on real documents, and label any written demo corpus as a demo.
- **Personal names leak into the entity table,** creating a DPDP surface. *Mitigation:* the name filter in both extractors, ID and secret masks, and GC on source delete.
- **Poisoning through shared terms.** *Mitigation:* per-source cap, df damping, rerank gate, verbatim evidence, no auto-merge, and pytest poisoning cases.
- **Drift blocks approvals and rollbacks** once a graph digest enters the manifest. *Mitigation:* decide the drift semantics before KG-2 (open question 4).
- **Paid work is lost on failure,** because the ingest transaction stays open during model calls. *Mitigation:* persist extraction separately or use a post-commit job before the model extractor ships.
- **Costs read as $0** if a model is pinned without a price row. *Mitigation:* the pre-work test.
- **Cross-source leaks arrive with the org library.** *Mitigation:* the per-hop filter and its test are already in place; plan re-keying with the library decision.
- **Scope creep.** The full feature list was 21-28 weeks. *Mitigation:* every step after KG-0 ships only on per-type eval evidence, through the normal version approval.

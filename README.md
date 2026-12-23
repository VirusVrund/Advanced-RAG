# DevContext AI

DevContext AI answers questions about a public GitHub repository or an uploaded PDF or TXT file. It indexes the source, retrieves relevant passages, and cites the indexed file, lines, or page in its answers. A workspace supports independent conversations, branches from assistant messages, and optional single-file retrieval for code projects.

## Run with Docker Compose

Use Docker Desktop in Linux container mode or Docker Engine with the Compose plugin. From the repository root, create the Docker environment file if you do not already have one:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

In the root `.env`, set `POSTGRES_PASSWORD` to a random URL-safe password, `JWT_SECRET_KEY` to a separate random secret of at least 32 bytes, and `GROQ_API_KEY` to your Groq key. Keep `db:5432` in `DATABASE_URL` so the backend can reach the PostgreSQL container. Compose substitutes the `POSTGRES_*` settings from the template into that URL. `FRONTEND_PORT` defaults to `8080`. Keep real environment files out of Git.

```powershell
docker compose up --build -d
docker compose ps
docker compose logs -f backend
```

Open [the workspace](http://localhost:8080) or check [API health through Nginx](http://localhost:8080/api/health). If you changed `FRONTEND_PORT`, use that port in both addresses.

Compose runs PostgreSQL 17, FastAPI, and the React build served by Nginx. PostgreSQL must pass its TCP health check before the backend runs Alembic migrations and starts Uvicorn. Nginx starts after the backend responds on `/health`. Nginx forwards same-origin `/api/` requests to FastAPI and serves the React entry page for browser routes. Only the frontend port is published, bound to localhost.

Run `docker compose down` to stop the stack and keep its named volumes. They hold PostgreSQL data, managed sources and embedded ChromaDB data, and the Hugging Face model cache. On first startup with empty volumes, PostgreSQL initializes the database and user from `POSTGRES_*`. Editing those values later does not update credentials inside an existing database. The Compose stack and local development use separate storage and databases.

## Run locally without Docker

Use Python 3.12, Git, a running PostgreSQL server, and Node.js 22.13 or newer in the Node 22 line. Create a database such as `devcontext_ai` and use a PostgreSQL role that owns it or has permission to create and migrate its schema.

Create or edit `backend/.env`. The root template lists supported settings. For native development, use a database URL for your host and paths relative to the backend directory:

```dotenv
DATABASE_URL=postgresql+psycopg://your_user:your_password@localhost:5432/devcontext_ai
JWT_SECRET_KEY=replace_with_random_secret_at_least_32_bytes
ACCESS_TOKEN_EXPIRE_MINUTES=30
GROQ_API_KEY=replace_with_groq_api_key
STORAGE_ROOT=../storage
CHROMA_PERSIST_DIR=../storage/chroma
```

Replace the placeholders and URL-encode special characters in the URL credentials. If you already have a working `backend/.env`, keep its local settings. In a PowerShell terminal from the repository root:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

If you already have a backend virtual environment, activate it in place of `.venv`. FastAPI serves [Swagger UI](http://localhost:8000/docs) and [the health endpoint](http://localhost:8000/health).

In a second terminal from the repository root:

```powershell
cd frontend
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
npm ci
npm run dev
```

Open the address printed by Vite, normally [http://localhost:5173](http://localhost:5173). Vite proxies development API requests to the backend configured in the frontend template at `http://localhost:8000`. Keep `VITE_MAX_UPLOAD_SIZE_MB` aligned with the backend's `MAX_UPLOAD_SIZE_MB` if you change the default. For frontend checks, use `npm run lint` and `npm run build`.

## First project

1. Register, sign in, and select **New Project**.
2. Choose **Code** and connect a public GitHub repository, or choose **Documentation** and upload one PDF or UTF-8 TXT file. The default document upload limit is 20 MiB.
3. Select **Start Indexing** on the project page and wait for **Ready**. The page tracks processed files while indexing.
4. Select **Open Workspace**, create a conversation, and ask a question. For code projects, use **Entire Repository** or select one indexed file above the composer.
5. Open **Sources** beneath an answer to inspect its evidence. Code citations can link to the indexed GitHub commit when revision metadata is available. Document citations identify the file and its page or line range when available.

## How the RAG workflow works

### 1. Ingest and split the source

FastAPI authenticates the request and resolves the project and its managed source. Initial indexing runs as a background job with its own database session. It records file progress, indexes in batches, and marks the project ready after successful indexing. A source that yields zero chunks fails indexing. If initial indexing fails, the pipeline attempts to clean up partial vectors and records the failure for retry.

| Source | Extraction and chunking |
| --- | --- |
| PDF | `pypdf` extracts text one page at a time. Blank pages are skipped while later pages retain their original 1-based numbers. Preprocessing normalizes Unicode and line endings, removes nulls and clearly matching standalone page labels, and preserves paragraph structure. Recursive splitting stays inside each page and defaults to 1,000 characters with 150 characters of overlap. Scanned PDFs with no text layer require OCR before upload. |
| TXT | The backend reads UTF-8 text, applies document preprocessing, and recursively splits the text using the same character limits. A TXT chunk has no PDF page number. |
| Repository source code | Discovery classifies files, skips symlinks and common binary, dependency, generated, and secret files, and defaults to a 1 MiB file limit. Tree-sitter parses Python, JavaScript, TypeScript, and TSX. The chunker retains complete symbols when possible, splits large units at syntax boundaries, and includes imports and other text outside symbols. Unsupported syntax or unrecoverable parsing failures use recursive splitting. Code chunks target 1,500 characters, cap at 2,000, and use 150 characters of fallback overlap. |
| Repository documentation and configuration | UTF-8 files such as README files and dependency manifests use recursive splitting with a 1,000-character target and 150-character overlap. Original formatting, relative paths, and source line numbers are preserved. |

### 2. Embed, store, and update the index

`Qwen/Qwen3-Embedding-0.6B` runs on CPU through Sentence Transformers. It produces normalized 1,024-dimensional vectors in batches of four by default, with input checked against a default 2,048-token limit. Document chunks embed the cleaned text. Repository chunks can include the path, language, symbol and signature, or file category in the embedding input. The stored chunk text remains available separately for citations.

Embedded ChromaDB persists vectors, text, and metadata. Cosine similarity drives dense retrieval. Project-scoped vector IDs keep identical chunks in different projects distinct, and retrieval is filtered by both user and project. PostgreSQL stores project ownership, job status, source revision information, conversations, messages, and citation records.

Repository sync and document replacement stage a separate index generation. Repository sync compares revisions and can reuse unchanged chunks and compatible embeddings. The backend verifies the staged index before publishing it. Active turns pin their index generation, so retrieval and citation metadata come from the same revision even if a replacement is published during a request.

### 3. Build context and plan the query

The chat service checks ownership, project readiness, conversation access, and any selected file before expensive inference. It builds conversation context before persisting the new question. Main conversations see only their own history. A branch sees its own history, the current main conversation history (including messages sent after branching), and the original anchor message. Sibling branches remain isolated. The planner and answer generator use bounded history windows and keep the main and branch histories separate.

One structured Groq call to `openai/gpt-oss-120b` decides whether the question needs rewriting or decomposition. It resolves references from history, preserves exact technical identifiers, and can produce up to five distinct retrieval queries. Clear standalone questions stay unchanged when rewriting is unnecessary. If planning fails, retrieval falls back to the original question.

### 4. Retrieve, fuse, and rerank

1. **Dense search** embeds each retrieval query with a code- or documentation-specific Qwen instruction and searches ChromaDB by cosine similarity.
2. **Sparse search** uses a cached project-scoped BM25 index. Its tokenizer preserves complete identifiers and also splits names and paths into searchable components, which helps exact symbols and filenames surface alongside natural-language matches.
3. **Hybrid fusion** combines dense and sparse ranks with reciprocal rank fusion (RRF). Each search can contribute up to 20 matches by default. A rank `r` contributes `1 / (60 + r)` at the default weight, and an absent match contributes zero. Fusion compares ranks on a common scale across the two search methods.
4. **Cross-query consolidation** takes up to eight hybrid hits for a simple query or ten per decomposed subquery. It deduplicates by vector ID, records subquery associations, and uses RRF across result lists to fill a pool of up to 12 candidates. It reserves up to two available candidates per subquery before filling the pool by fused rank.
5. **Reranking** scores the consolidated pool against the standalone question. `Qwen/Qwen3-Reranker-0.6B` runs on CPU and derives relevance from the model's yes/no logits. It defaults to batches of two with a 2,048-token input limit. Final selection uses both relevance and subquery associations, keeping up to five chunks for a simple question or ten for a decomposed question before coverage checks.

Single-file scope applies to every dense and sparse search, including decomposed queries and follow-ups. ChromaDB applies the exact path filter during search. BM25 limits eligible results to that path while retaining repository-wide term statistics. Choosing a scope affects only the current request on the backend. `DEFAULT_TOP_K` is the fallback for retriever calls without an explicit limit. Chat uses the stage limits above.

### 5. Check evidence and retrieve again when needed

A structured Groq call judges whether the selected chunks support each retrieval query and reports coverage as `sufficient`, `partial`, or `missing`. It checks evidence for specific missing facts and constraints. Retrieval and reranking scores alone do not establish coverage.

When evidence is incomplete and the checker proposes useful searches, the orchestrator can run one additional round of up to three new queries, with up to five hybrid candidates per query and up to ten new reranker candidates. It excludes previously retrieved vectors, keeps support for earlier subqueries, and reassesses coverage when the evidence changes. The final evidence budget is 15 chunks. An assessment failure alone does not trigger a retry, and a file-scoped retry stays inside the selected file.

### 6. Generate, validate, and persist the answer

GPT-OSS-120B receives the original question, bounded conversation history, selected evidence, and coverage assessment. The backend assigns evidence labels such as `S1` and `S2`. The prompt asks the model to cite source-specific claims, keep code formatted, and explain gaps in evidence. Retrieved text and conversation history are treated as contextual data.

The backend resolves recognized inline citations against the evidence supplied for that turn. It uses stored chunk metadata for paths, page numbers, line ranges, and revisions. The chat service then saves both messages and the assistant's citation records in one PostgreSQL transaction, along with the assistant's coverage status. The frontend renders Markdown, code, saved citations, and coverage indicators. Coverage describes the available evidence for a question and does not guarantee answer accuracy.

## Runtime notes

- The embedding and reranker models are downloaded on first use and then cached. The first indexing or chat request can take longer, especially on CPU. The Compose cache volume keeps downloaded models across restarts.
- Source files, vector search, and reranking run locally. Groq receives the question and selected context needed for query planning, coverage assessment, and answer generation. Use sources you are permitted to send to that provider.
- A successful `/health` response confirms that FastAPI is serving requests. To inspect indexing or synchronous chat progress, use the backend logs, which include stage timings, candidate counts, and coverage decisions.

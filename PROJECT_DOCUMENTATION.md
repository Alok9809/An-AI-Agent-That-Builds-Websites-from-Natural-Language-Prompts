# FORMA — Complete Project Documentation

> **Tagline:** *"Give thought its form."*  
> **Subtitle:** *An AI Agent That Builds Websites from Natural Language Prompts*  
> **Repository Root:** `An-AI-Agent-That-Builds-Websites-from-Natural-Language-Prompts/`  
> **Active Git Branch (at time of analysis):** `feat/autonomous-ai-platform`  
> **Scope Note:** All findings below are derived strictly from static code inspection and runtime test/lint verification of the codebase as-is. Existing project source files were not modified. (Five pre-existing unstaged backend files—`backend/app/services/agent_orchestrator.py`, `backend/app/services/code_generator.py`, `backend/app/services/code_validator.py`, `backend/app/services/prompt_analyzer.py`, and `backend/tests/test_forma2_autonomous.py`—already had uncommitted changes in the working tree prior to documentation generation.)

---

## Table of Contents

1. [Executive Summary](#1-executive-summary)
2. [System Architecture & Diagrams](#2-system-architecture--diagrams)
3. [Technology Stack, Frameworks & Dependencies](#3-technology-stack-frameworks--dependencies)
4. [Configuration & Environment Variables](#4-configuration--environment-variables)
5. [Database Structure & Resilience Layer](#5-database-structure--resilience-layer)
6. [Authentication & Security Architecture](#6-authentication--security-architecture)
7. [Complete Backend API Reference](#7-complete-backend-api-reference)
8. [AI/ML & Multi-Agent Engine Deep Dive](#8-aiml--multi-agent-engine-deep-dive)
9. [Frontend Architecture, Components & In-Browser Bundler](#9-frontend-architecture-components--in-browser-bundler)
10. [Module Communication & End-to-End Execution Flows](#10-module-communication--end-to-end-execution-flows)
11. [Complete File-by-File Inventory](#11-complete-file-by-file-inventory)
12. [Testing & CI/CD Pipeline](#12-testing--ci-cd-pipeline)
13. [Existing Issues, Security Findings, Limitations & Pending Improvements](#13-existing-issues-security-findings-limitations--pending-improvements)

---

## 1. Executive Summary

**FORMA** is a full-stack, AI-driven web application synthesis platform built with a **React 19 + Vite 8 + Tailwind CSS v4** single-page application (SPA) frontend and a **FastAPI + Motor (MongoDB)** Python 3.12 backend. Users describe a desired website or full-stack web application in natural language and interactively iterate on, inspect, run, and export the generated software.

At its core, FORMA operates on two complementary execution tiers:

1. **Instant Client-Side Bootstrapping (`frontend/src/lib/`):** When a prompt is opened in `/builder`, `clientProjectGenerator.js` immediately synthesizes an initial multi-file React project so the studio renders instantaneously while connecting via Server-Sent Events (SSE) to the backend pipeline. Generated React projects are compiled and executed live inside a sandboxed `<iframe>` via an in-browser **@babel/standalone** Virtual CommonJS bundler (`reactPreviewBundler.js`).
2. **Autonomous Multi-Agent Backend Pipeline (`backend/app/services/`):** An orchestrated 10-task (`t1`–`t10`) workflow across 7 logical agent roles (`planner`, `architecture`, `frontend`, `backend`, `integration`, `testing`, `debugging`) converts prompts into validated multi-file applications supporting multiple target stacks:
   - **Frontend stacks:** `react-vite` (React + Vite + Tailwind CSS multi-page SPA with Role-Based Access Control) or `html-js` (standalone responsive HTML5 + CSS + JS).
   - **Backend stacks:** `fastapi` (Python), `node-express` (Express ESM), or `none`.
   - **Database targets:** `mongodb`, `postgresql`, `mysql`, `sqlite`, or `none` (generated backends inspect configured URIs and gracefully fall back to in-memory seed stores or SQLite files when no external URI is provided).
   - **Autonomous Validation & Repair:** Static structural/AST/import/export checks (Levels 1–2), optional live Vite/Node/Python build and functional `/health` checks (Levels 3–5), and iterative debugging repair via `debugging_loop.py` and `sandbox_runner.py`.

Alongside the builder, FORMA includes a full **authentication & security suite** (`Argon2id` password hashing, SHA-256 session tokens in MongoDB with TTL expiry, HttpOnly cookies paired with Bearer tokens, Google OAuth2 SSO, 6-digit OTP/link email verification via SMTP or console outbox, password recovery, DNS MX deliverability checking, and sliding-window rate limiting) plus **project persistence, versioned undo/redo history, iterative AI edits, workspace sandboxing, and HTML/ZIP export**.

---

## 2. System Architecture & Diagrams

### 2.1 High-Level System Topology

```mermaid
flowchart TB
    subgraph Browser["Client Browser (React 19 + Vite 8 SPA)"]
        UI["Pages: Landing, Auth, Dashboard, BuilderPage"]
        Ctx["AuthContext + localStorage(forma_auth_token)"]
        Bundler["reactPreviewBundler (@babel/standalone Virtual CJS)"]
        Iframe["Preview Iframe (srcDoc or /api/workspaces/:id/preview/)"]
        API["lib/api.js + Services + EventSource (SSE)"]
    end

    subgraph DevProxy["Vite Dev Server (:5173)"]
        Proxy["/api/* Proxy -> http://127.0.0.1:8000"]
    end

    subgraph Backend["FastAPI Backend (backend/app/main.py :8000)"]
        Routers["Routers: /api/auth, /api/projects, /api/generations, /api/builder, /api/workspaces"]
        Security["Core: config, security (Argon2id/SHA-256/MX DNS), rate_limiter"]
        AuthSvc["AuthService + EmailService"]
        ProjSvc["ProjectService (CRUD, Undo/Redo, Export ZIP/HTML)"]
        BuilderSvc["AIBuilderService + ModificationEngine + ProjectMemory"]
        Orchestrator["AgentOrchestrator (10 Tasks / 7 Agent Roles)"]
        Validator["CodeValidator + DebuggingLoop"]
        WSSandbox["WorkspaceManager + SandboxRunner"]
    end

    subgraph Data["Persistence Layer"]
        Mongo["MongoDB Atlas / Local (Motor AsyncIO)"]
        MemDB["InMemoryAsyncCollection Shadow Failover"]
        FS["Local Disk Workspaces (./workspaces/<project_id>) + .forma/memory.json + Git"]
    end

    subgraph External["External Services & Runtimes"]
        LLMs["AI Providers: Ollama (Local), Groq, HuggingFace, Gemini, OpenAI"]
        OAuth["Google OAuth2"]
        SMTP["SMTP Server (TLS)"]
        ChildProcs["Child Subprocesses: Vite (:free) / Uvicorn or Node (:free)"]
    end

    UI --> Ctx --> API
    UI --> Bundler --> Iframe
    API --> Proxy --> Routers
    Routers --> Security
    Routers --> AuthSvc --> Mongo
    AuthSvc --> SMTP
    AuthSvc --> OAuth
    Routers --> ProjSvc --> Mongo
    Routers --> BuilderSvc --> Orchestrator
    Orchestrator --> LLMs
    Orchestrator --> Validator --> WSSandbox
    WSSandbox --> FS
    WSSandbox --> ChildProcs
    Mongo -. "TLS / AutoReconnect Failover" .-> MemDB
```

### 2.2 Multi-Agent Generation & Validation Pipeline (`AgentOrchestrator`)

```mermaid
flowchart TD
    Start["POST /api/generations -> GET /api/generations/{id}/stream (SSE)"] --> T1
    T1["t1 [planner]: analyze_prompt_requirements_async -> ProjectSpecification"] --> CheckSpec{"Spec Valid?"}
    CheckSpec -- "SpecificationValidationError" --> FailSpec["SSE stage: error (strict no-fallback on bad layout)"]
    CheckSpec -- "Valid" --> T2["t2 [planner]: stage=planning (pages, roles, entities, spec)"]
    T2 --> T3["t3 [architecture]: plan_architecture_async / deterministic -> ArchitecturePlan + topo order"]
    T3 --> T4["t4 [architecture]: workspace_manager.apply_operations (scaffold directories)"]
    T4 --> T5["t5 [frontend]: Synthesize foundation + pages + App.jsx (semaphore concurrency)"]
    T5 --> T6{"include_backend?"}
    T6 -- "Yes" --> RunBE["t6 [backend]: Generate backend/*.py or *.js in topological order"]
    T6 -- "No" --> SkipBE["t6 [backend]: skipped"]
    RunBE --> T7
    SkipBE --> T7
    T7["t7 [integration]: Verify Vite proxy, apiClient.js, /health route & build_project_index"] --> T8
    T8["t8 [testing] + t9 [debugging]: run_autonomous_debug_loop"]
    T8 --> ValLoop{"Level 1-2 Static (+ Level 3-5 Live Build if enabled)"}
    ValLoop -- "Errors & iter < MAX_REPAIR_ITERATIONS" --> Repair["Hook/Icon auto-fix -> LLM file repair -> DebuggingAgent patch -> re-sync"]
    Repair --> ValLoop
    ValLoop -- "Failed at limit" --> FailBuild["SSE stage: error"]
    ValLoop -- "Passed" --> T10["Save .forma/memory.json + Git Checkpoint -> stage: preview_starting (96%)"]
    T10 --> Persist["Persist Project + v1 Snapshot (user != guest, <=10MB payload guard)"]
    Persist --> Done["SSE stage: complete (100%)"]
```

### 2.3 Authentication & Google OAuth Flow

```mermaid
sequenceDiagram
    actor User
    participant FE as React SPA (Login/Register/PublicOnlyRoute)
    participant API as FastAPI (/api/auth)
    participant Svc as AuthService + Security
    participant DB as MongoDB / InMemory
    participant Mail as EmailService / SMTP

    Note over User,Mail: Email/Password Registration & Verification
    User->>FE: Submit Register Form (Zod validated)
    FE->>API: POST /api/auth/register
    API->>Svc: Rate limit check + Argon2id hash + insert user
    Svc->>DB: Store user + SHA-256 OTP/token in email_verifications
    Svc->>Mail: Send 6-digit OTP & verification link (DNS MX check if SMTP)
    API-->>FE: 201 Created (Set-Cookie forma_session + forma_csrf + JSON token)

    Note over User,Mail: Google OAuth2 Login
    User->>FE: Click Continue with Google
    FE->>API: GET /api/auth/google
    API-->>User: 302 Redirect -> accounts.google.com/o/oauth2/v2/auth
    User-->>API: GET /api/auth/google/callback?code=...
    API->>API: Exchange code for access_token & fetch /userinfo
    API->>Svc: get_or_create_google_user + create_session
    API-->>FE: 302 Redirect to FRONTEND_ORIGIN/login?session_token=...&token=...&redirect=/dashboard (+ Set-Cookie)
    FE->>FE: PublicOnlyRoute / LoginPage saves token to localStorage('forma_auth_token')
    FE->>API: GET /api/auth/me (Cookie + Bearer)
    API-->>FE: 200 UserResponse -> Redirect /dashboard
```

### 2.4 Database Collection Schema (`erDiagram`)

```mermaid
erDiagram
    users {
        objectid _id PK
        string name
        string email UK
        string password_hash
        boolean email_verified
        boolean is_active
        string google_id
        string avatar_url
        datetime created_at
        datetime updated_at
    }
    sessions {
        string session_id_hash UK
        string user_id FK
        datetime created_at
        datetime expires_at "TTL(0)"
        string user_agent
        string ip_address
        boolean is_revoked
    }
    password_resets {
        string token_hash UK
        string user_id FK
        string email
        datetime created_at
        datetime expires_at "TTL(0)"
        boolean is_used
        datetime used_at
    }
    email_verifications {
        string token_hash UK
        string user_id FK
        string email
        string otp_hash
        datetime created_at
        datetime expires_at "TTL(0)"
        boolean is_used
    }
    projects {
        string id UK
        string user_id FK
        string name
        string prompt
        string framework
        string category
        object design_system
        object specification
        string html
        object files
        string device
        string status
        int version
        datetime created_at
        datetime updated_at
    }
    project_versions {
        string id PK
        string project_id FK
        int version_number
        string prompt
        string html
        object files
        datetime created_at
    }
    generations {
        string generation_id UK
        string user_id FK
        string project_id
        string prompt
        string framework
        string status
        int progress
        string current_step
        object result
        string error
        datetime created_at
        datetime updated_at
    }
    conversations {
        string project_id FK
        string role
        string message
        datetime created_at
    }

    users ||--o{ sessions : "owns"
    users ||--o{ password_resets : "requests"
    users ||--o{ email_verifications : "verifies"
    users ||--o{ projects : "owns"
    users ||--o{ generations : "triggers"
    projects ||--o{ project_versions : "tracks history"
    projects ||--o{ conversations : "records chat"
```

---

## 3. Technology Stack, Frameworks & Dependencies

### 3.1 Backend Dependencies (`backend/requirements.txt`)

| Package | Version Constraint | Actual Purpose in Codebase |
|---|---|---|
| `fastapi` | `>=0.115.0` | HTTP/REST & SSE web framework (`main.py`, `api/*.py`) |
| `uvicorn[standard]` | `>=0.30.0` | ASGI server (also invoked by `sandbox_runner.py` for generated FastAPI backends) |
| `pydantic` | `>=2.7.0` | Request/response DTOs & AI specification schemas (`schemas/*.py`) |
| `pydantic-settings` | `>=2.2.0` | Environment loading (`core/config.py`) |
| `python-dotenv` | `>=1.0.1` | `.env` file support |
| `pymongo` | `>=4.9.0` | MongoDB indexes (`ASCENDING`) & errors (`AutoReconnect`, `ServerSelectionTimeoutError`) |
| `motor` | `>=3.6.0` | Async MongoDB driver (`AsyncIOMotorClient`) |
| `dnspython` | `>=2.6.0` | SRV resolution + direct MX record lookup (`8.8.8.8`/`1.1.1.1`/`8.8.4.4`) in `core/security.py` |
| `argon2-cffi` | `>=23.1.0` | Argon2id password hashing in `core/security.py` |
| `pyjwt` | `>=2.8.0` | **Declared in `requirements.txt`, currently unused** (sessions use `secrets.token_urlsafe(32)` + SHA-256) |
| `email-validator` | `>=2.1.0` | Pydantic `EmailStr` + SMTP deliverability validation in `core/security.py` |
| `python-multipart` | `>=0.0.9` | FastAPI form parsing dependency |
| `httpx` | `>=0.27.0` | Async HTTP client for Ollama, HuggingFace Inference, Google OAuth2, & workspace preview proxy |
| `pytest` | `>=8.0.0` | Backend test runner (`pytest==9.1.1` installed in test environment) |
| `pytest-asyncio` | `>=0.23.0` | Async test execution support |
| `google-genai` | `>=0.1.0` | Official Gemini SDK (`genai.Client`) used by `GeminiProvider` |
| `openai` | `>=1.30.0` | Official AsyncOpenAI client used by `OpenAIProvider` |
| `groq` | `>=0.11.0` | Official AsyncGroq client used by `GroqProvider` |
| `huggingface-hub` | `>=0.23.0` | Listed dependency (note: `HuggingFaceProvider` calls `https://router.huggingface.co/v1/chat/completions` directly via `httpx`) |

### 3.2 Frontend Dependencies (`frontend/package.json`)

**Runtime Dependencies:**
| Package | Version | Purpose |
|---|---|---|
| `react` / `react-dom` | `^19.2.8` | UI library (SPA root + React 19 concurrent features) |
| `react-router-dom` | `^7.18.4` | Client-side routing (`AppRoutes.jsx`, `MemoryRouter` in tests) |
| `react-hook-form` | `^7.90.0` | Form state management on auth pages |
| `@hookform/resolvers` | `^6.0.0` | Bridges Zod validation schemas into `react-hook-form` |
| `zod` | `^4.6.7` | Client-side schema validation (`schemas/auth.schema.js`) |
| `lucide-react` | `^1.60.0` | UI icon system (also exposed inside virtual iframe preview) |
| `@babel/standalone` | `^8.1.3` | In-browser JSX/ESNext transpilation inside `reactPreviewBundler.js` |
| `jszip` | `^3.10.2` | Client-side `.zip` project archive generation (`ExportModal.jsx`, `BuilderPage.jsx`) |
| `clsx` | `^2.1.1` | Conditional class concatenation (`lib/utils.js`) |
| `tailwind-merge` | `^3.7.0` | Tailwind utility deduplication (`cn(...)`) |

**Dev & Testing Dependencies:**
- **Build & Styling:** `vite` (`^8.3.0`), `@vitejs/plugin-react` (`^6.1.1`), `tailwindcss` (`^4.3.3`), `@tailwindcss/vite` (`^4.3.3`), `typescript` (`~5.8.2`), `@types/node` (`^26.6.5`), `@types/react` (`^19.2.18`), `@types/react-dom` (`^19.2.7`)
- **Linting:** `eslint` (`^10.10.0`), `@eslint/js` (`^10.0.1`), `eslint-plugin-react-hooks` (`^7.1.1`), `eslint-plugin-react-refresh` (`^0.5.6`), `globals` (`^17.12.0`), `typescript-eslint` (`^8.72.0`)
- **Testing:** `vitest` (`^5.0.5`), `jsdom` (`^30.1.3`), `@testing-library/react` (`^16.3.3`), `@testing-library/dom` (`^10.4.2`), `@testing-library/user-event` (`^14.6.8`)

### 3.3 Documentation vs Codebase Reality Discrepancies

- `README.md` and `TechMarqueeSection.jsx` list **Vite 6**, whereas `frontend/package.json` uses **Vite `^8.3.0`**.
- `TechMarqueeSection.jsx` advertises **Claude 3.5 Sonnet**, **Gemini 1.5 Pro**, **Groq**, **Ollama**, and **HuggingFace**, but there is no Anthropic SDK or `ClaudeProvider` anywhere in `backend/`.
- `README.md` states `gemini-2.5-flash` primary, `Vitest - 63 Passed` (text says 62), and `Pytest - 16 Passed`, whereas the codebase actually has **65 Vitest tests** and **78 Pytest tests** collected, with `GEMINI_MODEL` defaulting to `gemini-3.8-flash` in `config.py`.

---

## 4. Configuration & Environment Variables

Settings are loaded by `Settings(BaseSettings)` in `backend/app/core/config.py` from `backend/.env` (`env_file=".env"`, `extra="ignore"`).

| Variable | Default in `config.py` | Local `backend/.env` Status / Notes |
|---|---|---|
| `PROJECT_NAME` / `TAGLINE` | `"FORMA"` / `"Give thought its form."` | Application branding |
| `ENV` | `"development"` | `backend/.env`: `development`; controls `is_production` |
| `MONGODB_URI` | `"mongodb://localhost:27017"` | Configured in `backend/.env` (`<SET:True>`, redacted); Atlas SRV in `.env.example` |
| `MONGODB_DATABASE` | `"forma_db"` | Set in `backend/.env`; `.env.example` suggests `forma_auth` |
| `FRONTEND_ORIGIN` | `"http://localhost:5173"` | Used for OAuth redirects & email links |
| `ALLOWED_ORIGINS` | `["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000"]` | CORS allowlist |
| `BACKEND_URL` | `"http://localhost:8000"` | Google OAuth callback base URL |
| `SESSION_SECRET` | Dev fallback string (65 chars) | Configured in `backend/.env` (`<SET:True>`, redacted) |
| `SESSION_COOKIE_NAME` | `"forma_session"` | HttpOnly session cookie key |
| `CSRF_COOKIE_NAME` | `"forma_csrf"` | Non-HttpOnly CSRF cookie key |
| `SESSION_MAX_AGE_SECONDS` | `604800` (7 days) | Standard session TTL |
| `SESSION_REMEMBER_ME_DAYS` | `30` | Extended session TTL when `remember_me=True` |
| `COOKIE_SECURE` | `False` | `cookie_secure_effective` returns `COOKIE_SECURE or is_production` |
| `COOKIE_SAMESITE` / `COOKIE_HTTPONLY` | `"lax"` / `True` | Cookie security flags |
| `PASSWORD_RESET_TOKEN_EXPIRE_MINUTES` | `60` | Password reset token TTL |
| `EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES` | `1440` | Link token TTL (24h) |
| `EMAIL_VERIFICATION_OTP_EXPIRE_MINUTES` | `15` | 6-digit OTP expiry (note `.env.example` omits this key) |
| `REQUIRE_EMAIL_VERIFICATION` | `True` | `backend/.env`: `true`; `.env.example`: `false` |
| `EMAIL_PROVIDER` | `"console"` | `backend/.env`: `smtp` |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_TLS` | `None` / `587` / `True` | `backend/.env`: `smtp.gmail.com` / `587` |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | `None` / `None` | Configured in `backend/.env` (`<SET:True>`, redacted) |
| `SMTP_FROM_EMAIL` | `"noreply@forma.ai"` | Configured in `backend/.env` |
| `AI_PROVIDER` | `"auto"` | `backend/.env`: `local_llm` (strict local Ollama isolation) |
| `LLM_BASE_URL` / `LLM_LOCAL_MODEL` | `None` / `"qwen2.5-coder:7b"` | `backend/.env`: `http://localhost:11434/v1` & `qwen2.5-coder:7b` |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | `None` / `"gemini-3.8-flash"` | `backend/.env`: key `<SET:True>`, model=`gemini-4-hydrogen` |
| `GROQ_API_KEY` / `GROQ_MODEL` | `None` / `"llama-3.3-70b-versatile"` | Supported in `backend/.env.example` & `config.py` |
| `HUGGINGFACE_API_KEY` / `HF_TOKEN` / `HUGGINGFACE_MODEL` | `None` / `None` / `"Qwen/Qwen2.5-Coder-32B-Instruct"` | Supported via HF Inference router |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | `None` / `"gpt-4o-mini"` | Supported via `AsyncOpenAI` |
| `AI_MAX_RETRIES` / `AI_TEMPERATURE` | `2` / `0.25` | LLM retry & sampling config |
| `AI_TIMEOUT_SECONDS` / `LOCAL_LLM_TIMEOUT_SECONDS` | `120` / `300` | Cloud vs Ollama request timeouts |
| `LOCAL_LLM_MAX_CONTEXT_CHARS` | `24000` | Context truncation ceiling for local models |
| `AI_NUM_CTX` / `AI_MAX_OUTPUT_TOKENS` | `None` / `None` | Optional overrides (preserves Ollama Modelfile defaults when `None`) |
| `AI_GENERATION_CONCURRENCY` / `AI_LOCAL_CONCURRENCY` | `2` / `1` | Async page generation semaphores |
| `AI_PLAN_ARCHITECTURE_WITH_LOCAL_LLM` | `True` | Enables LLM-driven `ArchitecturePlan` with local models |
| `AI_ENABLE_BACKEND_LLM` / `AI_ENABLE_INTEGRATION_AGENT` | `True` / `True` | Enables LLM synthesis for backend files & integration alignment |
| `WORKSPACES_DIR` | `<repo-root>/workspaces` (`parents[3] / "workspaces"`) | Disk root for generated workspaces; historical `backend/workspaces/` also exists on disk from earlier runs |
| `SANDBOX_MODE` | `"auto"` | `"auto"` / `"docker"` / `"local_restricted"` |
| `SANDBOX_INSTALL_TIMEOUT_SECONDS` / `SANDBOX_BUILD_TIMEOUT_SECONDS` | `180` / `120` | Subprocess command timeouts |
| `MAX_REPAIR_ITERATIONS` | `3` | Debug loop cap (`iteration` 0..`limit`) |
| `RUN_LIVE_BUILD_VALIDATION` | `False` | Controls whether `AgentOrchestrator` runs Level 3–5 live builds by default |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | `None` / `None` | Configured in `backend/.env` (`<SET:True>`, redacted) |
| `RATE_LIMIT_ENABLED` | `True` | Master toggle for `InMemoryRateLimiter` |
| `RATE_LIMIT_LOGIN_MAX` / `_WINDOW_SECONDS` | `5` / `60` | Login throttling (also reused by `/verify-email` as 10 per 60s, `/register` per settings) |
| `RATE_LIMIT_REGISTER_MAX` / `_WINDOW_SECONDS` | `5` / `60` | Registration throttling |
| `RATE_LIMIT_FORGOT_MAX` / `_WINDOW_SECONDS` | `3` / `300` | Password reset & resend verification throttling |

> **Security Hygiene Note:** Both `backend/.env` (54 lines) and `backend/env_credentials.txt` (54 lines) exist locally and contain configured credential keys (`MONGODB_URI`, `SESSION_SECRET`, `GEMINI_API_KEY`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`). `.gitignore` ignores `.env` and `backend/.env`, though `backend/env_credentials.txt` is excluded only by local `.gitignore` rules or must remain untracked. Neither file is included in exported ZIPs (`_is_safe_export_path` strips `.env`).

---

## 5. Database Structure & Resilience Layer

`backend/app/db/mongodb.py` implements `MongoDBManager`, managing 8 collections exposed as `@property` attributes:

1. `users`: Unique index on `email` (`_id` is MongoDB ObjectId or UUID fallback string; stores Argon2id `password_hash`, `email_verified`, `is_active`, `google_id`, `avatar_url`).
   - **Startup Seeding:** `seed_demo_user()` automatically creates `alex@forma.dev` (`Alex River`, password `FormaSecure2026!`, `email_verified=True`) if not present.
2. `sessions`: Unique index on `session_id_hash`, TTL index on `expires_at` (`expireAfterSeconds=0`), index on `user_id`.
3. `password_resets`: Unique index on `token_hash`, TTL index on `expires_at` (`expireAfterSeconds=0`), index on `user_id`.
4. `email_verifications`: Unique index on `token_hash`, TTL index on `expires_at` (`expireAfterSeconds=0`); stores both hashed verification URL `token_hash` and hashed 6-digit `otp_hash`.
5. `projects`: Unique index on `id`, indexes on `user_id` and `updated_at`. Stores `files` dictionary, `html`, `design_system`, `specification`, `version`, etc.
6. `project_versions`: Compound index on `[("project_id", ASCENDING), ("version_number", ASCENDING)]`. Enables lossless `undo_version` and `redo_version`.
7. `generations`: Unique index on `generation_id`, index on `user_id`. Tracks SSE progress (`status`, `progress`, `current_step`, `result`, `error`).
8. `conversations`: Index on `project_id`. Cleaned up alongside `projects` and `project_versions` on `ProjectService.delete_project`.

### Live Failover (`ResilientMongoCollection` & `InMemoryAsyncCollection`)

Every collection returned by `db_manager.get_collection(name)` is wrapped in `ResilientMongoCollection` backed by a process-wide `InMemoryAsyncCollection` shadow store:
- On startup, `MongoDBManager.connect()` opens `AsyncIOMotorClient` with `serverSelectionTimeoutMS=4000`, `connectTimeoutMS=4000`, and `socketTimeoutMS=5000`, then runs `admin.command("ping")`.
- If initial connection fails **or** any mid-stream database operation raises a TLS/SSL/socket/AutoReconnect error (`_is_connection_or_tls_error`), `_activate_fallback()` flips `_use_fallback = True`, `is_connected = False`, and transparently serves subsequent queries from the in-memory store (`InMemoryAsyncCursor` supports `$gt`, `$lt`, `$in`, `.sort()`, `.skip()`, `.limit()`).

---

## 6. Authentication & Security Architecture

### 6.1 Cryptography & Password Rules (`backend/app/core/security.py`)
- **Hashing:** Argon2id (`PasswordHasher(time_cost=2, memory_cost=65536, parallelism=1, hash_len=32, type=Type.ID)`).
- **Complexity (`PASSWORD_REGEX` & `validate_password_strength`):** 8–128 characters requiring at least one lowercase letter, one uppercase letter, one numeric digit, and one special symbol.
- **Tokens & Secrets:** Session IDs (`generate_secure_token(32)`), CSRF tokens (`generate_csrf_token()` -> 48 hex chars), and numeric OTPs (`generate_otp(6)` via `secrets.randbelow`) are generated using Python's CSPRNG. Session IDs, reset tokens, verification tokens, and OTPs are stored **only as SHA-256 digests (`hash_token`)**.
- **Anti-Timing Comparison:** `constant_time_compare` wraps `hmac.compare_digest`.

### 6.2 Email Deliverability & Dispatch (`EmailService`)
- Before SMTP dispatch, `validate_email_deliverability(email)` performs `socket.gethostbyname(domain)` and MX lookup via `email_validator` + `dnspython` against public DNS (`8.8.8.8`, `1.1.1.1`, `8.8.4.4`).
- `EmailService` dispatches HTML + plain-text emails over STARTTLS (`smtplib.SMTP`) when `EMAIL_PROVIDER == "smtp"` and falls back to console logging + an in-memory `dev_outbox` list (`EmailMessageRecord`) for development and automated testing.

### 6.3 Rate Limiting (`InMemoryRateLimiter`)
- Thread-safe sliding-window in-memory tracker keyed by `"{action}:{identifier}"` (combining client IP from `x-forwarded-for` / `request.client.host` and normalized email where applicable).
- Applied on `/register` (`ip`), `/login` (`ip:email`), `/forgot-password` (`ip:email`), `/reset-password` (`ip`, using login limits), `/verify-email` (`ip:email_or_anon`, 15 attempts/60s), and `/resend-verification` (`ip:email`).

### 6.4 CSRF, Session Transport & Sandboxing
- **Session Cookies + Bearer Fallback:** Auth endpoints set two cookies—HttpOnly `forma_session` and readable `forma_csrf`—and `/register`, `/verify-email`, and `/google/callback` also expose `"token"` (`AuthResponse` or redirect URL) so the SPA (`AuthContext` + `api.js`) can store it in `localStorage['forma_auth_token']` and send `Authorization: Bearer <token>`. (`POST /api/auth/login` sets cookies without returning `"token"` in the JSON body.)
- **CSRF Verification Gap:** `verify_csrf_protection` is defined in `backend/app/api/deps.py` and imported in `backend/app/api/auth.py`, **but no FastAPI route uses `Depends(verify_csrf_protection)`**.
- **Workspace Path Jails (`WorkspaceManager`):** `sanitize_project_id` strips unsafe chars; `validate_relative_path` blocks null bytes, drive prefixes (`C:`), leading `/`, `..` traversal, and writes to `.git/` or `.forma/` or `.env`; `resolve_safe_path` verifies `target.relative_to(root)`.
- **Subprocess Sandboxing (`SandboxRunner`):** Validates executables against `ALLOWED_EXECUTABLES = {"npm", "npm.cmd", "node", "node.exe", "python", "python3", "uvicorn", "docker"}` (plus `sys.executable`), checks working directory confinement, and uses `build_sanitized_env()` to strip host secrets (`MONGODB_URI`, `SESSION_SECRET`, AI keys, SMTP credentials), keeping only `SAFE_ENV_KEYS` plus `CI="true"` and `BROWSER="none"`.

---

## 7. Complete Backend API Reference

All routers are mounted in `backend/app/main.py`:

### 7.1 System Endpoints (`main.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/` | Public | Service metadata, tagline, and auth endpoint directory |
| `GET` | `/health` | Public | Returns `{"status": "healthy", "database": "connected" \| "in-memory fallback active"}` |

### 7.2 Authentication Router (`/api/auth` — `backend/app/api/auth.py`)

| Method | Path | Auth | Request / Query | Response / Side Effects |
|---|---|---|---|---|
| `GET` | `/api/auth/google` | Public | — | `302` redirect to Google OAuth2 consent screen (or `400` if unconfigured) |
| `GET` | `/api/auth/google/callback` | Public | `code`, `error` | Exchanges token + userinfo, provisions user & session, sets cookies, `302` redirects to `FRONTEND_ORIGIN/login?session_token=...&token=...&redirect=/dashboard` |
| `POST` | `/api/auth/register` | Public (RL) | `RegisterRequest` | `201 AuthResponse`; creates user + session; sends 6-digit OTP email; sets `forma_session` & `forma_csrf` cookies |
| `POST` | `/api/auth/login` | Public (RL) | `LoginRequest` | `200 AuthResponse`; enforces Argon2id check + rate limits; sets cookies |
| `POST` | `/api/auth/logout` | Cookie / Bearer | — | Revokes session hash in DB, deletes session & CSRF cookies, returns `MessageResponse` |
| `GET` | `/api/auth/me` | `get_current_user` | — | Returns `UserResponse` |
| `POST` | `/api/auth/forgot-password` | Public (RL) | `ForgotPasswordRequest` | Always returns generic `MessageResponse` (anti-enumeration) |
| `POST` | `/api/auth/reset-password` | Public | `ResetPasswordRequest` | Validates password strength & token, updates hash, marks `email_verified=True`, revokes session(s) |
| `POST` | `/api/auth/verify-email` | Public (RL) | `VerifyEmailRequest` (`token` or `email`+`otp`) | Marks `email_verified=True`, auto-logs in user with session + cookies (`200 AuthResponse`) |
| `POST` | `/api/auth/resend-verification` | Public (RL) | `ResendVerificationRequest` | Invalidates previous tokens and dispatches new OTP + link (`200 MessageResponse`) |

### 7.3 Generations & Builder Router (`/api/generations` & `/api/builder` — `backend/app/api/builder.py`)

| Method | Path | Auth | Request | Response |
|---|---|---|---|---|
| `POST` | `/api/generations` | Optional (`get_optional_user`) | `GenerationCreateRequest` | `201 GenerationStatusResponse` (`generation_id`, initial status `analyzing`, progress `5`) |
| `GET` | `/api/generations/{generation_id}` | **None** | Path `generation_id` | `200 GenerationStatusResponse` (or `404`) |
| `GET` | `/api/generations/{generation_id}/stream` | Optional (`get_optional_user`) | Path `generation_id` | `text/event-stream` SSE executing `AgentOrchestrator.execute_pipeline`, auto-cancels on disconnect |
| `POST` | `/api/generations/{generation_id}/cancel` | **None** | Path `generation_id` | `{"status": "cancelled" \| "not_found", "generation_id": ...}` |
| `GET` | `/api/builder/status` | **None** | Query `verify_inference: bool` | Active provider diagnostics (`configured_provider`, `active_provider`, `active_model`, `providers`, `generation_settings`, `local_health`) |
| `POST` | `/api/builder/verify-model` | **None** | `{}` | Calls `get_provider_diagnostics_async(verify_inference=True)` |
| `POST` | `/api/builder/edit` | **None** | `BuilderStatelessEditRequest` | Modifies in-memory/guest project `files` via `edit_stateless_files`; returns `files`, `modified_paths`, `summary`, `html` (`422` on validation error) |

### 7.4 Projects Router (`/api/projects` — `backend/app/api/projects.py`)

*Every endpoint on `/api/projects` enforces `Depends(get_current_user)` and ownership (`user_id` check).*

| Method | Path | Request / Query | Response / Notes |
|---|---|---|---|
| `POST` | `/api/projects` | `ProjectCreate` | `201 ProjectResponse`; creates v1 snapshot in `project_versions` |
| `GET` | `/api/projects` | `limit` (1–200), `skip` (>=0) | `ProjectListResponse` sorted by `updated_at` desc |
| `GET` | `/api/projects/{project_id}` | — | `ProjectResponse` (`403` if wrong owner, `404` if missing) |
| `PATCH` | `/api/projects/{project_id}` | `ProjectUpdate` | `ProjectResponse`; increments `version` & stores version doc if `html` or `files` changed |
| `DELETE` | `/api/projects/{project_id}` | — | `204`; deletes `projects`, `project_versions`, and `conversations` |
| `POST` | `/api/projects/{project_id}/duplicate` | — | Copies project under new UUID (`"{name} (Copy)"`, v1) |
| `GET` | `/api/projects/{project_id}/history` | — | Ordered list of `ProjectVersionResponse` (`version_number` asc) |
| `POST` | `/api/projects/{project_id}/undo` | — | Restores `version - 1` (`400` at v1) |
| `POST` | `/api/projects/{project_id}/redo` | — | Restores `version + 1` (`400` if no newer version) |
| `POST` | `/api/projects/{project_id}/edit` | `ProjectEditRequest` | Context-aware AI/fallback edit, saves new version + workspace sync + git checkpoint |
| `GET` | `/api/projects/{project_id}/export/html` | — | Attachment download (`text/html`) |
| `GET` | `/api/projects/{project_id}/export/zip` | — | Validated ZIP stream (`testzip()` verified, excludes secrets/build dirs via `_is_safe_export_path`) |

### 7.5 Workspaces & Sandbox Router (`/api/workspaces` — `backend/app/api/workspaces.py`)

*Note: None of the `/api/workspaces/*` endpoints currently attach `get_current_user`.*

| Method | Path | Request | Response / Action |
|---|---|---|---|
| `POST` | `/api/workspaces/{project_id}/sync` | `SyncWorkspaceRequest` | Syncs files into `./workspaces/{project_id}`, creates git checkpoint |
| `GET` | `/api/workspaces/{project_id}/files` | — | Reads non-ignored files from disk workspace |
| `POST` | `/api/workspaces/{project_id}/operations` | `ApplyOperationsRequest` | Runs `FileOperation` batch (`create_file`, `update_file`, `delete_file`, `create_directory`, `rename_file`) |
| `POST` | `/api/workspaces/{project_id}/build` | `WorkspaceBuildRequest` | Runs `run_autonomous_debug_loop(..., run_live_build=True)` if `auto_repair=True`, else `sandbox_runner.run_build_validation` |
| `POST` | `/api/workspaces/{project_id}/run` | Optional `SyncWorkspaceRequest` | Starts isolated frontend (Vite / `http.server`) & backend (`server.js` / `uvicorn`) child processes |
| `POST` | `/api/workspaces/{project_id}/stop` | — | Terminates frontend/backend process trees for workspace |
| `GET` | `/api/workspaces/{project_id}/status` | — | Returns mode (`local_restricted` or `docker`), isolation notice, ports, preview URL, & tail logs |
| `GET` | `/api/workspaces/{project_id}/preview/` & `/{subpath:path}` | — | HTTP reverse proxy to `http://127.0.0.1:{frontend_port}/{subpath}`, rewriting root-absolute `src=`/`href=` HTML paths to `/api/workspaces/{project_id}/preview/...` and injecting `<base href="...">` |

---

## 8. AI/ML & Multi-Agent Engine Deep Dive

### 8.1 Multi-Provider Abstraction (`backend/app/services/ai_provider.py`)
- **Providers:** `LocalOllamaProvider`, `GroqProvider`, `HuggingFaceProvider`, `GeminiProvider`, `OpenAIProvider`, and `UnconfiguredAIProvider`.
- **Provider Resolution (`get_ai_provider`):**
  - **Explicit mode (`AI_PROVIDER != "auto"`):** Instantiates only the selected provider (`ollama` aliases to `local_llm`). If misconfigured/missing key or URL, returns `UnconfiguredAIProvider` and **never silently falls back to cloud APIs**.
  - **Auto mode (`AI_PROVIDER == "auto"`):** Checks `local_llm` -> `groq` -> `huggingface` -> `gemini` -> `openai` -> `UnconfiguredAIProvider`.
- **Local LLM Hardening (`LocalOllamaProvider`):**
  - Strips `<think>...</think>` chain-of-thought tags (e.g., Qwen3 reasoning blocks) via `strip_think_tags()`.
  - Detects thinking models (`_is_thinking_model`) and can attach `reasoning_effort="none"` when supported, automatically retrying without `reasoning_effort` or `options` if the local server rejects unsupported fields (`400`).
  - Uses explicit `connect=15s / read=timeout_seconds` `httpx` timeouts and tracks HTTP `404` missing-model or unreachable host conditions via `LocalProviderError`.
- **Resilient JSON Extraction (`extract_json_from_text` & `_repair_json_candidate`):** Handles markdown fences, preamble prose, trailing commas before `}`/`]`, unclosed braces/brackets/quotes from truncated responses, and retries with repair prompts inside `BaseAIProvider.generate_json`.

### 8.2 Requirement Analysis (`backend/app/services/prompt_analyzer.py`)
- Produces a strict Pydantic v2 `ProjectSpecification` defining `brand_name`, `slug`, `roles` (RBAC permissions), `pages` (`widgets`, `entities_used`, `interactive_actions`, `roles_allowed`), `entities` (`fields`, `sample_records`), `color_palette`, `typography`, `ui_preferences`, `navigation_structure`, `frontend_stack` (`react-vite` | `html-js`), `backend_stack` (`node-express` | `fastapi` | `none`), `database_type` (`mongodb` | `postgresql` | `mysql` | `sqlite` | `none`), `api_requirements`, and `database_requirements`.
- **Layout Style Strictness:** Normalizes synonyms (`"modern"`, `"minimal"`, `"dashboard"`, `"ecommerce"`, `"portfolio"`, etc.) using contextual prompt inference (`normalize_layout_style`), raising `SpecificationValidationError` after retry if an LLM emits an unmappable layout style instead of silently falling back.
- **Stack Detection (`_detect_requested_stack` & `_reconcile_requested_stack`):** Honors explicit user keywords (`node.js`/`express` -> `node-express`; `postgres`/`mysql`/`sqlite`/`mongodb`; portfolio/landing keywords without SaaS CRUD keywords -> `backend_stack="none"` & `editorial_showcase`).
- **Bootstrap Palette Override:** `_extract_color_preferences` picks domain-aware palettes and strips generic default blue (`#3867FF`) or Bootstrap gray (`#343A40`) unless explicitly requested.

### 8.3 Architecture Planning (`backend/app/services/architecture_planner.py`)
- Outputs `ArchitecturePlan` containing `directories`, `planned_files` (`PlannedFileSpec` with normalized layers `config`, `style`, `data`, `service`, `hook`, `component`, `page`, `entry`, `backend`, `startup`, `test`, `docs`), `dependencies`, `topological_order`, `dependency_health` (cycle/duplicate/missing dep diagnostics), `api_contracts`, and `database_schemas`.
- `resolve_dependency_order()` uses Kahn-style topological sorting sorted by architectural `LAYER_ORDER` while detecting circular and missing dependencies.

### 8.4 Orchestrator & Staged Code Synthesis (`agent_orchestrator.py` & `code_generator.py`)
- `AgentOrchestrator.execute_pipeline` seeds deterministic baseline files via `synthesize_project_from_spec` (providing complete `package.json`, Tailwind/Vite configs, `seedData.js`, `apiClient.js`, `useAppStore.js`, reusable UI primitives `AppShell`/`AuthModal`/`DataTable`/`EntityFormModal`, RBAC `App.jsx`, page components, and FastAPI/Express backend scaffolding + `start.sh`/`start.bat`), then selectively upgrades each page (`src/pages/*.jsx`) and backend code file (`backend/*.py` or `backend/*.js`) via LLM calls bounded by concurrency semaphores.
- Generated page files pass through `sanitize_llm_page_theme()` (replacing Bootstrap `#343a40`/`#0056b3` or light `bg-white`/`text-gray-900` classes when `theme_mode == "dark"`), `_find_missing_react_hooks()`, and `validate_project_files()`.
- File outcomes are classified per file as `AI_GENERATED`, `BASELINE_GENERATED`, `AI_REPAIRED`, `BUILD_VERIFIED`, `FUNCTIONALLY_TESTED`, or `FAILED`.

### 8.5 Validation, Debugging Loop & Project Memory (`code_validator.py`, `debugging_loop.py`, `project_memory.py`, `modification_engine.py`)
- **`code_validator.py` (`validate_project_files`):**
  - Auto-injects missing `import React` in `.jsx` and maps foreign icon library imports (`HiOutline*`, `Fa*`, `Md*`, `Ai*`, `Fi*`, `Bs*`, etc.) to valid `lucide-react` symbols via `_ICON_ALIAS_MAP` (51 explicit entries) and keyword heuristics in `_map_foreign_icon_to_lucide`.
  - Level 1: Empty critical files, `package.json` & `backend/package.json` JSON/dependency presence, missing required layers (`config`, `data`, `hook`, `page`, `entry`, `backend`), circular/duplicate planned paths.
  - Level 2: Balanced JS/JSX delimiters (`_check_balanced_delimiters`), leaked Python `def` syntax in JS, Python `ast.parse()` on `.py`, relative import file existence and named/default export symbol matching, external package allowlist (`SUPPORTED_FRONTEND_PACKAGES`), duplicate import identifiers, missing React hook imports, `export default` enforcement in `src/pages/` & `src/components/`.
  - `repair_project_files_async()` deterministically injects missing React hook imports, requests targeted LLM fixes for remaining errors (up to 5 files per pass), and repairs `backend/server.js` `createApp()` contract mismatches.
- **`debugging_loop.py`:** Runs up to `MAX_REPAIR_ITERATIONS` (`3`) iterations combining Level 1–2 checks, Level 3 (`npm install`/`npm run build`, `node --check`, `py_compile`), and Level 4–5 (`FastAPI TestClient /health` & `/openapi.json` probes, Node `--test tests/health.test.js`), calling `repair_project_files_async` and targeted LLM file fixes on failure.
- **`project_memory.py` & `modification_engine.py`:** Persists `.forma/memory.json` per workspace storing original requirements, architecture summary, API contracts, symbolic export index, modification log, and error/fix history. Targeted edits select only impacted + wiring files within character budgets (12k chars for local LLMs) via `select_token_budget_context`.

---

## 9. Frontend Architecture, Components & In-Browser Bundler

### 9.1 Routes & Access Control (`frontend/src/routes/AppRoutes.jsx`)
- `/` -> `LandingPage`
- `/login`, `/register`, `/forgot-password` -> wrapped in `PublicOnlyRoute` (sanitizes `redirect` param via `getSafeRedirectUrl` preventing `//` or `:` open redirects; absorbs `?session_token=` / `?token=` from OAuth redirects into `localStorage`)
- `/reset-password`, `/verify-email` -> open routes
- `/dashboard`, `/builder` -> wrapped in `ProtectedRoute` (enforces `isAuthenticated` and redirects unverified users with `user.email_verified === false` to `/verify-email`)
- `*` -> 404 fallback view

### 9.2 In-Browser Virtual Preview Bundler (`frontend/src/lib/reactPreviewBundler.js`)
- Multi-file generated React projects (`src/App.jsx`, `src/pages/*`, `src/components/*`, `src/hooks/*`, `src/data/*`, `src/services/*`) execute directly inside the browser without needing Vite dev servers:
  1. Ignores `backend/`, `node_modules/`, `tests/`, config files (`vite.config.js`, etc.).
  2. Concatenates custom CSS (stripping `@import 'tailwindcss'`) and embeds Tailwind CSS CDN (`https://cdn.tailwindcss.com`) plus React 18 UMD (`unpkg.com/react@18` / `react-dom@18`) in a generated HTML document.
  3. Transforms all project JS/JSX/TS/TSX modules client-side using **`@babel/standalone`** (`presets: ['env', 'react']`) with a custom AST visitor `importMetaToShimPlugin` converting `import.meta` to `__formaImportMeta` (`env.MODE = 'preview'`, etc.).
  4. Executes modules using an injected `customRequire` CommonJS registry resolving relative `./`/`../` paths and mapping `'react'`, `'react/jsx-runtime'`, `'react-dom'`, `'react-dom/client'`, `'react-router-dom'`, `'clsx'`, `'tailwind-merge'`, and `'lucide-react'` (`LucideIcons` Proxy SVG factory with `ICON_SHAPES` + circular SVG fallback for unknown icons).
  5. Wraps runtime error propagation via `window.onerror` / `unhandledrejection` and `window.parent.postMessage({ type: 'FORMA_PREVIEW_ERROR', ... }, '*')`.

### 9.3 Studio Pages & Dual Design Themes
The frontend exhibits distinct visual palettes across pages/eras:
- **Marketing & Auth Surfaces:** `LandingPage` uses Obsidian `#08080A` (with WebGL2 `LightTunnel.jsx`, `HeroSection`, `TechMarqueeSection`, `BentoGridSection`, `HowItWorksSection`, `ComponentLibraryShowcase`, `PricingSection`, `CtaSection`, `LandingNavbar`, `LandingFooter`), `ProtectedRoute`/`PublicOnlyRoute` spinners use `#09090B` + `#FF6326` flame accents, and `AuthLayout` renders a light `#F8F9FA` ambient backdrop card shell.
- **Deep Space Void Studio (`#080B14` / Electric Indigo `#3867FF` / Cyber Magenta `#F052C7`):** Used in `DashboardPage.jsx` (`1,256` lines) and `BuilderPage.jsx` (`1,725` lines) alongside `ProjectCodeEditor.jsx` and `ExportModal.jsx`.
- **Notable Structural Observation:** `PreviewCanvas.jsx`, `CodeViewer.jsx`, `GenerationProgress.jsx`, and `PromptBar.jsx` are covered by unit tests in `frontend/src/tests/` but are **not imported** by `BuilderPage.jsx`, which implements its own studio header, 3-pane layout (`Preview` / `Doc` / `Code` / `Mesh` tabs), file tree editor (`ProjectCodeEditor`), and sandbox server runner controls (`Run Sandbox`, `Stop Sandbox`, build/verify actions). Note also that `AuthContext.jsx` currently exports `{ user, ... }` and `ProtectedRoute`/`PublicOnlyRoute`/`LoginPage` interact with `localStorage['forma_auth_token']` primarily when OAuth/register/verify tokens are returned.

---

## 10. Module Communication & End-to-End Execution Flows

1. **Auth & Session Bootstrap:** `App.jsx` wraps `AppRoutes` in `AuthProvider`. On mount, `AuthContext` calls `authService.getCurrentUser()` -> `api.get('/api/auth/me')`. `api.js` attaches `credentials: 'include'`, `x-csrf-token` (from `document.cookie` `forma_csrf`), and `Authorization: Bearer` (from `localStorage['forma_auth_token']`). Vite proxies `/api` to `127.0.0.1:8000` in development.
2. **Prompt -> Live Generation:**
   - User types a prompt in `DashboardPage` (or clicks a template pill / attaches a file whose name is optionally appended) -> navigates to `/builder?prompt=...`.
   - `BuilderPage` boots an instant client preview via `generateClientProject(prompt)` and simultaneously calls `builderService.startGeneration({ prompt, framework, style_preferences })` (`POST /api/generations`) and opens an `EventSource` to `/api/generations/{id}/stream`.
   - Backend `stream_generation` streams JSON SSE chunks from `AIBuilderService.stream_generation_events` -> `AgentOrchestrator.execute_pipeline`, updating MongoDB `generations` progress and persisting the completed project (`user_id != "guest"`).
   - `BuilderPage` updates the canvas as `stage` advances (`analyzing`, `planning`, `architecture`, `scaffolding`, `frontend_generation`, `backend_generation`, `integration`, `validation`, `testing`, `debugging`, `preview_starting`, `complete`).
3. **Iterative Editing & Versioning:**
   - Submitting follow-up instructions in `BuilderPage` calls either `projectService.editWithAI(projectId, { prompt, selected_element })` (`POST /api/projects/{id}/edit` for saved DB projects) or `builderService.editFiles(...)` (`POST /api/builder/edit` for guest/unsaved projects).
   - Backend loads `.forma/memory.json`, runs `modify_project_files_async`, validates & auto-repairs, increments `project.version`, appends to `project_versions`, syncs the workspace on disk, and records a git checkpoint.
4. **Live Workspace Sandbox Mode:**
   - From `BuilderPage`, clicking sandbox run invokes `POST /api/workspaces/{project_id}/run`, which starts Vite/Node/FastAPI subprocesses on dynamically bound free ports (`127.0.0.1:<port>`). The preview `<iframe>` points at `/api/workspaces/{project_id}/preview/`, proxied cleanly by FastAPI.
5. **Export Flow:**
   - `BuilderPage` and `ExportModal` support client-side multi-file ZIP bundling via `JSZip` or backend `/api/projects/{id}/export/html` & `/api/projects/{id}/export/zip`.

---

## 11. Complete File-by-File Inventory

### 11.1 Root, DevOps & Workspace Folders

| Path | Lines / Size | Purpose |
|---|---|---|
| `README.md` | 448 lines / 23.6 KB | Project overview, setup guide, API table, milestone roadmap (partially outdated vs current multi-agent & Vite 8 state) |
| `.env.example` | 51 lines / 1.7 KB | Root reference env template for auth/Mongo/SMTP/OAuth settings |
| `.gitignore` | 98 lines / 1.4 KB | Excludes `.env`, `node_modules`, `dist`, `__pycache__`, `workspaces/`, `.venv`, etc. |
| `.vscode/settings.json` | 8 lines / 161 B | VS Code workspace settings (`git.ignoreLimitWarning`, YAML schema mappings) |
| `.github/workflows/ci.yml` | 84 lines / 1.9 KB | GitHub Actions workflow with `frontend` and `backend` jobs (Node 22, Python 3.12, Mongo 7.0) |
| `workspaces/*` | 13 subdirs (`ws-api-check` + 12 UUID dirs) | Active workspace root (`config.py` `WORKSPACES_DIR`); each contains generated app, `.git/`, and `.forma/memory.json` |
| `backend/workspaces/*` | 12 subdirs (`live-sms-check`, `ws-api-check`, `ws-app`, 9 UUID dirs) | Historical workspace folders created when running from `backend/` prior to `parents[3]` normalization |

### 11.2 Backend (`backend/`)

| Path | Lines | Exports / Key Symbols & Role |
|---|---|---|
| `backend/.env` | 54 | Active local environment configuration (gitignored; sets `AI_PROVIDER=local_llm`, `EMAIL_PROVIDER=smtp`) |
| `backend/.env.example` | 97 | Extended backend env template including Ollama, Groq, HF, Gemini, OpenAI, and Sandbox vars |
| `backend/env_credentials.txt` | 54 | Local credential copy on disk (**sensitive file—should not be committed or shared**) |
| `backend/.gitignore` | 11 | Local ignores (`workspaces/`, `.env`, caches) |
| `backend/pytest.ini` | 3 | Configures `testpaths = tests` and `norecursedirs = workspaces .git __pycache__ .venv venv node_modules dist` |
| `backend/requirements.txt` | 19 | Python dependency pins |
| `backend/app/__init__.py` | 0 | Package marker |
| `backend/app/main.py` | 75 | `app`, `lifespan`, CORS setup, router mounts, `home()`, `health_check()` |
| `backend/app/core/config.py` | 125 | `Settings`, `settings`, `_REPO_ROOT_WORKSPACES` |
| `backend/app/core/rate_limiter.py` | 57 | `InMemoryRateLimiter`, `rate_limiter` sliding-window rate limiter |
| `backend/app/core/security.py` | 141 | Argon2id (`ph`, `hash_password`, `verify_password`), `validate_password_strength`, `hash_token`, `constant_time_compare`, `generate_csrf_token`, `generate_otp`, `validate_email_deliverability` |
| `backend/app/db/mongodb.py` | 545 | `MongoDBManager` (`db_manager`), `ResilientMongoCollection`, `ResilientCursor`, `InMemoryAsyncCollection`, `InMemoryAsyncCursor`, indexes, `seed_demo_user()` |
| `backend/app/schemas/auth.py` | 88 | `RegisterRequest`, `LoginRequest`, `ForgotPasswordRequest`, `ResetPasswordRequest`, `VerifyEmailRequest`, `ResendVerificationRequest`, `UserResponse`, `AuthResponse`, `MessageResponse` |
| `backend/app/schemas/generation.py` | 255 | `ProjectSpecification`, `ArchitecturePlan`, `PlannedFileSpec`, `AgentTaskSpec`, `FileOperation`, `FileOperationBatch`, `SpecificationValidationError`, entity/role/page/palette/UI/API sub-models |
| `backend/app/schemas/projects.py` | 90 | `ProjectCreate`, `ProjectUpdate`, `ProjectResponse`, `ProjectListResponse`, `ProjectVersionResponse`, `ProjectEditRequest`, `BuilderStatelessEditRequest`, `GenerationCreateRequest`, `GenerationStatusResponse` |
| `backend/app/api/deps.py` | 88 | `get_client_ip`, `get_current_user`, `verify_csrf_protection`, `to_user_response` |
| `backend/app/api/auth.py` | 453 | Auth & OAuth endpoints (`google_login`, `google_callback`, `register`, `login`, `logout`, `get_me`, `forgot_password`, `reset_password`, `verify_email`, `resend_verification`) |
| `backend/app/api/builder.py` | 154 | `router` (`/api/generations`), `builder_router` (`/api/builder`), `get_optional_user`, SSE streaming |
| `backend/app/api/projects.py` | 223 | `router` (`/api/projects`), CRUD, duplicate, history/undo/redo, AI edit, `_is_safe_export_path`, HTML/ZIP exports |
| `backend/app/api/workspaces.py` | 142 | `router` (`/api/workspaces`), sync, files, operations, build, run, stop, status, `proxy_workspace_preview` |
| `backend/app/services/auth_service.py` | 458 | `AuthService` (`auth_service`): user lifecycle, Argon2id verification, sessions, password resets, OTP verification, Google OAuth provisioning |
| `backend/app/services/email_service.py` | 320 | `EmailService` (`email_service`), `EmailMessageRecord`, HTML/text templates, SMTP TLS dispatch & `dev_outbox` |
| `backend/app/services/project_service.py` | 247 | `ProjectService` (`project_service`): project CRUD, ownership verification, `project_versions` history, undo/redo, duplicate |
| `backend/app/services/ai_provider.py` | 1014 | `BaseAIProvider`, `GroqProvider`, `HuggingFaceProvider`, `GeminiProvider`, `OpenAIProvider`, `LocalOllamaProvider`, `UnconfiguredAIProvider`, `extract_json_from_text`, `strip_think_tags`, `get_ai_provider`, diagnostics |
| `backend/app/services/prompt_analyzer.py` | 1489 | `analyze_prompt_requirements_async`, `_build_generic_fallback_specification`, `normalize_layout_style`, `_reconcile_requested_stack`, legacy `generate_website_html`, `modify_website_html_async` |
| `backend/app/services/architecture_planner.py` | 718 | `plan_architecture_async`, `build_deterministic_architecture_plan`, `resolve_dependency_order`, `normalize_planned_file_layer` |
| `backend/app/services/agent_orchestrator.py` | 850 | `AgentOrchestrator`, `sanitize_llm_page_theme`, `summarize_file_statuses`, `_check_backend_module_quality` |
| `backend/app/services/ai_builder_service.py` | 332 | `AIBuilderService` (`ai_builder_service`): generation record persistence, SSE coordinator, cancellation tracking, `edit_website`, `edit_stateless_files` |
| `backend/app/services/code_generator.py` | 2567 | `synthesize_project_from_spec`, `generate_project_staged_async`, React+Vite & HTML-JS builders, FastAPI & Node-Express scaffolding, `_extract_export_signature` |
| `backend/app/services/code_validator.py` | 734 | `validate_project_files`, `repair_project_files_async`, `SUPPORTED_FRONTEND_PACKAGES`, `_repair_invalid_lucide_icons`, `_find_missing_react_hooks`, delimiter & import/export contract validation |
| `backend/app/services/debugging_loop.py` | 179 | `run_autonomous_debug_loop`, `identify_affected_files` |
| `backend/app/services/modification_engine.py` | 380 | `modify_project_files_async`, `_apply_structural_modification`, `_select_relevant_files` |
| `backend/app/services/project_memory.py` | 274 | `build_project_index`, `analyze_change_impact`, `select_token_budget_context`, `build_project_context`, `record_modification`, `record_error_and_fix`, `.forma/memory.json` I/O |
| `backend/app/services/project_generator.py` | 85 | Synchronous compatibility wrappers (`detect_domain`, `generate_multi_file_project`, `modify_project_files`) |
| `backend/app/services/sandbox_runner.py` | 524 | `SandboxRunner` (`sandbox_runner`), `ManagedRuntime`, `build_sanitized_env`, `find_free_port`, build/functional validation & dev server lifecycle |
| `backend/app/services/workspace_manager.py` | 273 | `WorkspaceManager` (`workspace_manager`), `WorkspaceSecurityError`, `sanitize_project_id`, `validate_relative_path`, file ops, sync, git checkpoints |
| `backend/tests/test_auth.py` | 255 | 12 unit/integration tests for auth, resets, and rate limits |
| `backend/tests/test_autonomous_platform.py` | 557 | 17 tests (16 offline + 1 env-gated live Ollama test) covering Ollama isolation, jails, env sanitization, memory, debug loop, ZIP export, Mongo TLS failover, RBAC, preview proxy |
| `backend/tests/test_builder_projects.py` | 468 | 8 tests (7 offline + 1 env-gated live LLM test) covering AI status, SSE stream, CRUD, edits, 6 domain fallbacks |
| `backend/tests/test_forma2_autonomous.py` | 497 | 11 tests covering dynamic Ollama payloads, topo sort, multi-page AI generation, Express `createApp` repair, hook repair, Heroicons repair, shared UI primitive signatures |
| `backend/tests/test_layout_validation.py` | 268 | 30 parametrized/unit tests enforcing `layout_style` normalization and strict retry/error behavior |

### 11.3 Frontend (`frontend/`)

| Path | Lines | Exports / Key Symbols & Role |
|---|---|---|
| `frontend/package.json` | 47 | React 19, Vite 8.3, Tailwind 4.3, Babel standalone, JSZip, Vitest 5, ESLint 10 |
| `frontend/package-lock.json` | 4958 | Exact lockfile |
| `frontend/vite.config.js` | 39 | `@/` alias, `/api` proxy -> `http://127.0.0.1:8000`, `jsdom` Vitest config (`testTimeout: 15000`) |
| `frontend/eslint.config.js` | 35 | Flat ESLint config (`@eslint/js`, `react-hooks`, `react-refresh`, `no-unused-vars: warn`) |
| `frontend/jsconfig.json` | 13 | IDE path alias (`@/*` -> `./src/*`) |
| `frontend/index.html` | 17 | Entry HTML loading Google Fonts (`Plus Jakarta Sans`, `Space Grotesk`) & `/src/main.jsx` |
| `frontend/public/favicon.svg` | 12 | Custom FORMA logo SVG |
| `frontend/README.md` | 34 | Standard Vite template README |
| `frontend/.gitignore` | 24 | Ignores `node_modules`, `dist`, logs, local env files |
| `frontend/src/main.jsx` | 15 | ReactDOM `createRoot` mounting `<App />` |
| `frontend/src/App.jsx` | 20 | Wraps `BrowserRouter` + `AuthProvider` + `AppRoutes` |
| `frontend/src/index.css` | 319 | Tailwind CSS v4 import, font themes, custom obsidian/flame design variables, scrollbar & keyframes |
| `frontend/src/routes/AppRoutes.jsx` | 85 | `AppRoutes` defining all public, auth, protected, and 404 routes |
| `frontend/src/context/AuthContext.jsx` | 117 | `AuthContext`, `AuthProvider` (`login`, `register`, `verifyOtp`, `logout`, `refreshUser`) |
| `frontend/src/context/useAuth.js` | 10 | `useAuth` hook with provider boundary assertion |
| `frontend/src/lib/api.js` | 87 | `ApiError`, `request()`, `api` (`get`, `post`, `put`, `patch`, `delete`) with CSRF + Bearer + cookie support |
| `frontend/src/lib/utils.js` | 11 | `cn(...)`, `getCookie(name)` |
| `frontend/src/lib/clientProjectGenerator.js` | 121 | `generateClientProject` instant React starter files for builder bootstrapping |
| `frontend/src/lib/reactPreviewBundler.js` | 410 | `bundleMultiFileProject` (`@babel/standalone` + `importMetaToShimPlugin` + `customRequire` virtual runtime) |
| `frontend/src/schemas/auth.schema.js` | 112 | `loginSchema`, `registerSchema`, `forgotPasswordSchema`, `resetPasswordSchema`, `evaluatePasswordStrength` |
| `frontend/src/services/auth.service.js` | 70 | `authService` REST client for `/api/auth/*` |
| `frontend/src/services/builder.service.js` | 116 | `builderService` REST + `EventSource` client for `/api/generations`, `/api/builder`, `/api/workspaces` |
| `frontend/src/services/project.service.js` | 91 | `projectService` REST client for `/api/projects/*` + export URLs |
| `frontend/src/pages/LandingPage.jsx` | 145 | Marketing landing page composing hero, marquee, bento grid, workflow, component showcase, pricing, CTA |
| `frontend/src/pages/LoginPage.jsx` | 221 | Email/password sign-in, Google OAuth button & query-token absorption |
| `frontend/src/pages/RegisterPage.jsx` | 260 | Sign-up form with live `PasswordStrengthMeter` and terms acceptance |
| `frontend/src/pages/ForgotPasswordPage.jsx` | 131 | Password reset request form |
| `frontend/src/pages/ResetPasswordPage.jsx` | 229 | Token-based password reset page (note `revokeSessions` checkbox is local-only) |
| `frontend/src/pages/VerifyEmailPage.jsx` | 327 | 6-digit OTP entry + query-token auto-verification + resend timer |
| `frontend/src/pages/DashboardPage.jsx` | 1256 | Authenticated dashboard: prompt composer, file attachment UI, rotating headline, project cards CRUD, search/tab filters |
| `frontend/src/pages/DashboardPlaceholderPage.jsx` | 12 | Re-export wrapper rendering `DashboardPage` |
| `frontend/src/pages/BuilderPage.jsx` | 1725 | Full-screen AI studio: SSE progress, chat timeline, multi-tab (`Preview`/`Doc`/`Code`/`Mesh`) workspace, live sandbox controls, section tree, ZIP/HTML export |
| `frontend/src/components/auth/AuthLayout.jsx` | 103 | Split-layout Obsidian + light card shell for auth views |
| `frontend/src/components/auth/PasswordStrengthMeter.jsx` | 80 | Visual strength meter and checklist |
| `frontend/src/components/auth/ProtectedRoute.jsx` | 31 | Auth + email verification route guard |
| `frontend/src/components/auth/PublicOnlyRoute.jsx` | 51 | Redirect guard + OAuth query token capture + open-redirect sanitizer |
| `frontend/src/components/builder/CodeViewer.jsx` | 387 | Standalone HTML/CSS/JS tabbed code viewer with syntax highlight & download (unused in `BuilderPage`) |
| `frontend/src/components/builder/ExportModal.jsx` | 297 | Project file manifest + client JSZip bundle downloader |
| `frontend/src/components/builder/GenerationProgress.jsx` | 305 | Standalone 4-phase progress bar & collapsible log drawer (unused in `BuilderPage`) |
| `frontend/src/components/builder/PreviewCanvas.jsx` | 539 | Standalone device preview frame with error boundary & HTML bundler (unused in `BuilderPage`) |
| `frontend/src/components/builder/ProjectCodeEditor.jsx` | 292 | File-tree sidebar + editable code workspace used inside `BuilderPage` |
| `frontend/src/components/builder/PromptBar.jsx` | 252 | Standalone prompt input with style presets & suggestion chips (unused in `DashboardPage`/`BuilderPage`) |
| `frontend/src/components/landing/*` | 10 files (1,646 lines total) | `BentoGridSection` (153), `ComponentLibraryShowcase` (211), `CtaSection` (67), `HeroSection` (284), `HowItWorksSection` (110), `InteractiveBuilderPreview` (424), `LandingFooter` (41), `LandingNavbar` (120), `PricingSection` (93), `TechMarqueeSection` (151) |
| `frontend/src/components/motion/*` | 8 files (829 lines total) | `Dock` (51), `HorizonBloom` (66), `InfiniteMarquee` (37), `LightTunnel.css` (14), `LightTunnel` (555 WebGL2 shader), `ShinyText` (29), `SpotlightCard` (73), `TrueFocus` (44) |
| `frontend/src/components/ui/*` | 4 files (243 lines total) | `Button` (42), `FormaLogo` (94), `GoogleIcon` (27), `Input` (80) |
| `frontend/src/tests/*` | 8 files (1,090 lines total) | `auth.test.jsx` (14), `builderStudio.test.jsx` (9), `codeViewer.test.jsx` (5), `dashboard.test.jsx` (12), `exportModal.test.jsx` (5), `generationProgress.test.jsx` (5), `previewCanvas.test.jsx` (7), `promptBar.test.jsx` (8) — **65 total tests** |

---

## 12. Testing & CI/CD Pipeline

### 12.1 GitHub Actions (`.github/workflows/ci.yml`)
Triggered on `push` / `pull_request` to `main`, `develop`, and `aditya` (plus `workflow_dispatch`):
- **`frontend` job (Ubuntu, Node 22):** `npm install --legacy-peer-deps`, `npm test` (`vitest run`), `npm run build`. *(Note: `npm run lint` is not executed in CI.)*
- **`backend` job (Ubuntu, Python 3.12, MongoDB 7.0 service container):** `pip install -r requirements.txt`, `python -m compileall -q app`, `python -m pytest -v` (`ENV=test`, `EMAIL_PROVIDER=console`, `REQUIRE_EMAIL_VERIFICATION=true`).

### 12.2 Observed Local Verification Results (Latest Runs)

| Check | Command Run | Outcome | Details |
|---|---|---|---|
| **Frontend Lint** | `npm run lint` (`eslint .`) | **Passed** (`exit 0`) | `0 errors, 21 warnings` (all `no-unused-vars`: `PreviewCanvas.jsx` 1, `ProjectCodeEditor.jsx` 3, `reactPreviewBundler.js` 1, `DashboardPage.jsx` 16) |
| **Frontend Unit Tests (Default Pool)** | `npm test` (`vitest run`) | **Failed** (`exit 1`) | Caught 8 unhandled worker errors: `[vitest-pool-runner]: Timeout waiting for worker to respond` spawning `forks` workers concurrently on Windows |
| **Frontend Unit Tests (Threads No-Isolate)** | `npx vitest run --pool=threads --no-isolate` | **Passed** (`exit 0`) | **8 test files passed, 65 tests passed** in `48.08s` (`promptBar` 8, `codeViewer` 5, `dashboard` 12, `auth` 14, `generationProgress` 5, `previewCanvas` 7, `exportModal` 5, `builderStudio` 9). *(With `threads` + default `isolate: true`, 5 files / 46 tests passed while 3 workers timed out at ~41s jsdom startup each.)* |
| **Backend Test Suite** | `python -m pytest -v` | **1 Failed, 75 Passed, 2 Skipped** (`exit 1`, `129.47s`) | Failed: `tests/test_autonomous_platform.py::test_workspace_structured_file_operations_and_git_checkpoint` (`subprocess.TimeoutExpired` waiting 15s on `git commit`). Skipped: `test_live_ollama_qwen3_health_and_generation`, `test_real_llm_provider_end_to_end` (live env flags unset). Warnings: 3 Starlette per-request `cookies=` deprecation warnings. *(Note: On an earlier run before external workspace edits at 01:26, `test_heroicons_repaired_and_bootstrap_classes_sanitized` failed with `KeyError: 'cleaned_files'`; that case passed in the latest run.)* |

---

## 13. Existing Issues, Security Findings, Limitations & Pending Improvements

### 13.1 Critical & High-Severity Security Findings

1. **Unauthenticated Workspace, Generation & Stateless Edit Endpoints:**
   - `/api/workspaces/{project_id}/*` (`sync`, `files`, `operations`, `build`, `run`, `stop`, `status`, `preview/`), `GET /api/generations/{generation_id}`, `GET /api/generations/{generation_id}/stream`, `POST /api/generations/{generation_id}/cancel`, and `POST /api/builder/edit` do **not** require `get_current_user` or project ownership checks.
   - Any unauthenticated caller knowing or guessing a `project_id` can read workspace files, write arbitrary source files into workspaces, trigger `npm install` / `vite build` / dev servers, or proxy internal server ports.
2. **Double-Submit CSRF Protection Defined But Never Enforced:**
   - `verify_csrf_protection` (`backend/app/api/deps.py`) is imported in `backend/app/api/auth.py` line 26, yet zero endpoints declare `Depends(verify_csrf_protection)`. Cookie-authenticated mutations rely solely on `SameSite=lax` and CORS rather than active CSRF validation.
3. **OAuth Redirect URL Token Leakage & `localStorage` + `allow-same-origin` Risk:**
   - `google_callback` (`backend/app/api/auth.py` line 124) passes the raw session secret in the browser URL query string (`?session_token=...&token=...`), exposing tokens to browser history, proxy logs, and `Referer` headers.
   - The frontend stores session tokens in `localStorage['forma_auth_token']` (`AuthContext.jsx`, `api.js`), while both `BuilderPage.jsx` (lines 1383, 1392) and `PreviewCanvas.jsx` (line 522) render generated third-party/LLM HTML inside `<iframe sandbox="allow-scripts ... allow-same-origin">`. Combining `allow-scripts` and `allow-same-origin` on `srcDoc` or proxied `/api/workspaces/{id}/preview/` lets untrusted script output read `window.parent.localStorage.getItem('forma_auth_token')` and bypass sandbox isolation.
4. **Incomplete Multi-Session / Reset Token Revocation (`update_one` Bug & Unused UI Toggle):**
   - `AuthService.request_password_reset` (line 225) and `AuthService.reset_password` (line 280) call `.update_one(...)` instead of `.update_many(...)` when invalidating previous reset tokens and revoking active user sessions—meaning if a user has multiple active sessions, only one session document is revoked.
   - Additionally, `ResetPasswordPage.jsx` renders a `"Revoke all other active sessions"` checkbox (`revokeSessions` state, line 23/194), but `onSubmit` (lines 47–51) never sends this flag and `ResetPasswordRequest` has no field for it.
5. **Misleading Docker Sandbox Metadata Without Container Execution:**
   - `SandboxRunner.get_mode()` (`sandbox_runner.py` lines 86–90) returns `"docker"` whenever the `docker` binary exists on `PATH`, and `get_isolation_metadata("docker")` reports `"Executed inside ephemeral Docker container with memory/CPU caps."` However, `_run_allowlisted`, `run_build_validation`, `run_functional_runtime_checks`, and `start_project` exclusively spawn local `subprocess.Popen` processes and never construct a `docker run` invocation.
6. **Plaintext Credential Copy in `backend/env_credentials.txt`:**
   - Real keys exist inside `backend/env_credentials.txt` in plain text alongside `.env`, increasing accidental commit or backup exposure risk.

### 13.2 Functional Bugs & UX Gaps

1. **Duplicate Shadowed Function in `prompt_analyzer.py`:**
   - `_normalize_llm_spec_payload(raw, prompt)` is defined twice: an incomplete definition at lines 624–660 (lacking a `return` statement) followed by a full definition at lines 850–1112 that silently shadows it.
2. **`DashboardPage.jsx` State & Feature Gaps:**
   - `handleDuplicate` (lines 463–476) inserts an optimistic card with `id: "proj-<timestamp>"` (`proj-${Date.now()}`) and ignores the real UUID returned by `projectService.duplicateProject(project.id)`, causing subsequent opens/updates before reload to target a nonexistent ID.
   - `fileInputRef` file uploads only inject `Website based on attached design: ${attachedFile.name}` when `promptInput` is empty (binary/PDF/image contents are never read or uploaded to the backend).
   - `"Generate an image"` action pill sets text into the website prompt rather than generating or invoking an image asset pipeline.
   - `ARCHETYPES`, `handleEnhancePrompt`, `recentCount`, `draftsCount`, and 12+ imported icons are unused (generating 16 ESLint warnings).
3. **`BuilderPage.jsx` Placeholder Controls & Alert Popups:**
   - Bottom composer buttons `+` (`"Attach context or file"`, lines 1282–1288) and `<Mic />` (`"Voice command"`, lines 1303–1309) have no `onClick` handlers.
   - Canvas HUD tool switcher buttons (`select`, `text`, `pencil`, `box` via `setCanvasTool`) toggle local pill state without wiring click-to-inspect event listeners into the live preview iframe.
   - `handleUndo` and `handleRedo` (lines 682, 704) surface errors with blocking browser `alert()` dialogs instead of in-app banners/toasts.
   - **Browser-side React Bundler Routing Shim Limits:** `reactPreviewBundler.js` shims `react-router-dom` with no-op navigation stubs (`useNavigate` returns an empty function, `Link` calls `e.preventDefault()`, and `Routes` renders all child `<Route>` elements unconditionally), so multi-page interactive previews rely on React state navigation unless executed in the sandbox Vite server.
4. **Generated App Backend Depth & Auth Asymmetry:**
   - Generated FastAPI `auth.py` issues simple unsigned string tokens (`"signed:{role}"` or `"dev-role-token:{role}"`), whereas generated Node/Express `auth.js` implements real HMAC-SHA256 tokens.
   - Generated CRUD routes in both FastAPI (`routes.py`) and Node/Express (`routes.js`) primarily persist to in-memory seed lists (`init_collection` / `getStore`), while `database.py` / `db.js` mostly validate connection status rather than executing full ORM/SQL/MongoDB CRUD persistence queries per entity.
5. **Git Subprocess Timeout Flakiness on Windows:**
   - `WorkspaceManager.create_git_checkpoint` imposes a fixed `15s` timeout on `git init`/`add`/`commit`, causing intermittent `TimeoutExpired` failure under load (`test_workspace_structured_file_operations_and_git_checkpoint`).
6. **Vitest Windows Worker Pool Timeout:**
   - Default `vitest run` (`forks` pool) times out starting workers under `jsdom` startup overhead (`~41s` per isolated worker on Windows), requiring `--pool=threads --no-isolate` locally.

### 13.3 Architectural Debt & Documentation Drift

- **Dual Workspace Storage Directories:** Both `<repo-root>/workspaces/` (13 subdirs) and `backend/workspaces/` (12 older subdirs) exist on disk, and pytest test runs write workspace folders into `<repo-root>/workspaces/` (masked by `.gitignore` unless explicitly cleaned).
- **Orphaned Frontend Legacy Components & Split Visual Palettes:** `PreviewCanvas.jsx`, `CodeViewer.jsx`, `GenerationProgress.jsx`, `PromptBar.jsx`, `HorizonBloom.jsx`, `DashboardPlaceholderPage.jsx`, and `InteractiveBuilderPreview.jsx` are still maintained/tested separately from `BuilderPage.jsx` and `DashboardPage.jsx`, alongside mixed visual palettes across the app (`#09090B`/`#FF6326` on route-guard loaders, `#08080A` on `LandingPage`, `#F8F9FA` on `AuthLayout`, vs `#080B14`/`#3867FF`/`#F052C7` in Studio pages).
- **Dual Backend Generation Wrappers:** `project_generator.py` and `code_generator.generate_project_staged_async` remain alongside `AgentOrchestrator.execute_pipeline`.
- **Unused Dependency & Stale Docs:** `pyjwt` is unused in backend code; `.github/workflows/ci.yml` omits ESLint; `README.md` and landing copy advertise outdated versions (`Vite 6`), unsupported providers (`Claude 3.5 Sonnet`), and outdated test counts (`63`/`16`).

### 13.4 Recommended Pending Improvements (Prioritized)

1. **P0 — Enforce Auth, Ownership & CSRF on All Mutating/Execution Routes:** Add `Depends(get_current_user)` + ownership verification to `/api/workspaces/*`, `/api/generations/*`, and `/api/builder/edit`; wire `Depends(verify_csrf_protection)` onto cookie-authenticated mutating routes; exchange Google OAuth logins via short-lived one-time auth codes instead of query-string session tokens.
2. **P0 — Isolate Untrusted Preview Origins:** Remove `allow-same-origin` from `srcDoc` preview iframes (`BuilderPage.jsx`, `PreviewCanvas.jsx`), rely exclusively on HttpOnly cookies (removing `localStorage` session token storage), or serve live workspace previews on a separate origin/subdomain.
3. **P1 — Fix Multi-Session Revocation & Remove Dead Code:** Change `.update_one` to `.update_many` in `auth_service.py` (lines 225, 280), remove the shadowed `_normalize_llm_spec_payload` (lines 624–660 in `prompt_analyzer.py`), reconcile `DashboardPage.handleDuplicate` ID with the server response, and either implement real Docker `--network=none`/resource-capped execution in `sandbox_runner.py` or accurately report `"local_restricted"`.
4. **P1 — Unify Frontend Studio & Clean Lint Warnings:** Consolidate orphaned legacy builder components (`PreviewCanvas`, `CodeViewer`, `PromptBar`, `GenerationProgress`) with `BuilderPage`/`DashboardPage`, wire or remove inert controls (`+`, `Mic`, `canvasTool`), replace `alert()` with inline notifications, and resolve all 21 ESLint `no-unused-vars` warnings.
5. **P2 — Real Database Persistence in Generated Backends & CI Hardening:** Emit real Mongoose / SQLAlchemy / `pg` / `mysql2` queries when `database_type != "none"` and URI is present, upgrade generated FastAPI `auth.py` to signed JWT/HMAC tokens, add `npm run lint` to `.github/workflows/ci.yml`, configure Vitest pool/isolation defaults for Windows, increase `git commit` timeout / consolidate workspace folders, and synchronize `README.md` with actual architecture and test counts.

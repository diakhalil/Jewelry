# SheCraft 💍✨

SheCraft is a full-stack custom-jewelry web application. Customers browse and build rings, necklaces, bracelets and earrings, order them, and design pieces with **Ask SheCraft**, a multi-agent AI assistant that collects design requirements, answers jewelry questions from a knowledge base, checks the live catalog and generates a 3D preview of the finished ring.

## Team
- Dia Khalil
- Hala Hleiss
- Michelle Baalbaky
- Rama Toufayli

---

## Contents
- [Main features](#main-features)
- [Architecture](#architecture)
- [How the AI assistant works](#how-the-ai-assistant-works)
- [Project structure](#project-structure)
- [Prerequisites](#prerequisites)
- [Setup](#setup)
- [Running the app](#running-the-app)
- [Using Ask SheCraft](#using-ask-shecraft)
- [Changing builder options](#changing-builder-options)
- [Logs and demo mode](#logs-and-demo-mode)
- [Tests](#tests)
- [API routes](#api-routes)
- [Troubleshooting](#troubleshooting)

---

## Main features

**Storefront**
- Rings, necklaces, bracelets and earrings, with step-by-step builders for birthstone, charm and name pieces.
- Customer accounts, cart, checkout and order history.
- Designer accounts with a designer dashboard.
- Interactive 3D ring viewer (orbit, zoom, auto-rotate).

**Ask SheCraft (AI assistant)**
- **Design intake:** collects metal, inner diameter, style, gemstones, colors and cut step by step, or all at once from one message. Every choice is offered from the live MySQL catalog, with gemstone pictures and color swatches.
- **3D preview:** once a ring design is complete, it is validated and Blender generates a GLB model the customer can rotate in the browser.
- **Jewelry knowledge (RAG):** answers questions such as "What is the hardness of sapphire?" from indexed jewelry PDFs, with citations and, in server mode, matching images.
- **Live catalog questions:** "Which metals are available?" is answered by a read-only SQL agent.
- **Saved conversations:** chats are stored per account (or per guest session) and can be renamed or deleted.

Supported ring styles: **Celeste Solitaire** (one center stone), **Aurora Band** (three stones, each with its own gem and color) and **Tennis Horizon** (4–8 matching stones).

---

## Architecture

| Service | Port | Technology | Purpose |
|---|---|---|---|
| Frontend | 3000 | React, Three.js | Storefront and chat UI |
| Backend | 5000 | Node.js, Express | REST API, chat persistence, Blender preview generation |
| Agent service | 8002 | Python, FastAPI, LangGraph, LangChain | Supervisor and specialist agents |
| RAG service | 8000 | Python, FastAPI | Retrieval and answer generation over the jewelry PDFs |
| MySQL | 3306 | MySQL 8 | Catalog, inventory, orders, accounts, builder rules, chat history |
| Qdrant | 6333 | Docker | Vector database for text and image embeddings |

LLM and embeddings: Google Gemini (`gemini-3.5-flash-lite` by default, `gemini-embedding-2` for vectors).

---

## How the AI assistant works

Each chat turn runs through a LangGraph state graph:

```text
input_guard ──► supervisor ──► requirements_agent ──┐
     │              │    ──► jewelry_3d_agent ─────┤
     │              │    ──► rag_agent ────────────┼──► supervisor ──► validation ──► output_guard
     │              │    ──► database_agent ───────┘
     └──(unsafe)────┴──────────────────────────────────────────────────────────────► output_guard
```

- **Input guard / output guard:** block unsafe or out-of-scope input; bound and sanitize answers and sources.
- **Supervisor:** an LLM that routes each message (structured `SupervisorDecision`) and decides the next step after a specialist finishes.
- **Requirements agent:** the single owner of customer questions. It keeps a structured design brief, validates every choice against the catalog rules and shows a database-backed options panel. When the brief is complete it hands off to the 3D agent.
- **Database agent:** writes one read-only `SELECT`, which is validated against an approved schema before running.
- **3D agent:** plans the ring assembly from approved components. If a choice is missing or was not made by the customer, it hands the turn back to the Requirements agent instead of guessing.
- **RAG agent:** calls the RAG service, which searches Qdrant (dense vectors in server mode) and generates a cited answer.
- **Validation:** checks the planned assembly and, when requested, inventory and pricing evidence before a preview is generated.

Every agent is a LangChain ReAct loop with typed tools and Pydantic structured output. Graph state is checkpointed per conversation thread with LangGraph's in-memory checkpointer, so follow-up messages continue the same design.

---

## Project structure

```text
Jewelry/
├─ BackEnd/
│  ├─ index.js                       # Express entry point
│  ├─ shecraft-backend/src/          # app.js, routes, controllers, models, 3D preview generation
│  ├─ scripts/                       # seedDesignCatalog.js, migrateChatHistory.js
│  ├─ sql/                           # schema, seed data, color variants, visual assets, chat history
│  ├─ data/component_manifest.json   # approved 3D components and style mappings
│  └─ test/
├─ FrontEnd/shecraft-frontend/
│  └─ src/
│     ├─ pages/                      # storefront pages and builders
│     ├─ components/SheCraftChat.js  # Ask SheCraft chat UI
│     └─ config/jewelryOptions.json  # builder configuration (styles, sizes, counts, color limits)
├─ ai-service/
│  ├─ src/agents/                    # supervisor, requirements, jewelry_3d, rag, database, validation, guards
│  ├─ src/rag/                       # RAG service and PDF indexing pipeline
│  ├─ data/rag/                      # knowledge base PDFs
│  ├─ tests/
│  └─ logs/                          # agent and RAG logs (not committed)
├─ tools/                            # Blender generator and end-to-end test scripts
└─ compose.yaml                      # Qdrant container
```

---

## Prerequisites
- Node.js (LTS) and npm
- MySQL Server 8+
- Python 3.11 with the Windows `py` launcher
- Docker Desktop (for Qdrant)
- Blender (for 3D previews)
- A Google Gemini API key

---

## Setup

Run all commands from the repository root unless stated otherwise.

### 1. Environment files (never commit them)

**`BackEnd/.env`**
```env
PORT=5000
DB_HOST=localhost
DB_PORT=3306
DB_USER=root
DB_PASSWORD=your_mysql_password
DB_NAME=jewelry
JWT_SECRET=your_secret
```

**`ai-service/.env`** (copy from `ai-service/.env.example`)
```env
GEMINI_API_KEY=your_gemini_key
QDRANT_URL=http://localhost:6333
```
The agents read the MySQL connection from `BackEnd/.env` unless `DB_AGENT_*` values are set. For a shared deployment, use a separate SELECT-only MySQL account (`DB_AGENT_USER`, `DB_AGENT_PASSWORD`).

**`FrontEnd/shecraft-frontend/.env`**
```env
REACT_APP_API_URL=http://localhost:5000
```

### 2. Database

Each `mysql` command asks for your MySQL password. If `mysql` is not on your PATH, use its full path (for example `"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"`).

```powershell
cmd /c 'mysql -u root -p < "BackEnd\sql\Database jewelry.sql"'
cmd /c 'mysql -u root -p jewelry < "BackEnd\sql\Seed Data.sql"'
cmd /c 'mysql -u root -p jewelry < "BackEnd\sql\Gemstone Color Variants.sql"'

cd BackEnd
npm ci
npm run seed:design-catalog        # builder rules used by the assistant
npm run db:migrate:chat-history    # saved chat conversations
cd ..

cmd /c 'mysql -u root -p jewelry < "BackEnd\sql\Stone Visual Assets.sql"'   # must run after the seed
```

All scripts are safe to re-run. Run `npm run seed:design-catalog` again whenever `jewelryOptions.json` changes. The database starts without customers or designers; create a designer account before placing orders as a customer.

### 3. Python dependencies

```powershell
cd ai-service
py -3.11 -m pip install -r requirements.txt
cd ..
```

### 4. Vector database and indexing (needed for RAG images)

Start Docker Desktop, then:

```powershell
docker compose up -d qdrant
Invoke-RestMethod http://127.0.0.1:6333/collections
cd ai-service
py -3.11 -u .\src\rag\scripts\pipeline.py      # index the PDFs (first time, or when documents change)
cd ..
```

### 5. Frontend dependencies

```powershell
cd FrontEnd\shecraft-frontend
npm install
cd ..\..
```

---

## Running the app

Start each service in its own terminal:

```powershell
# 1. RAG service (port 8000)
cd ai-service; $env:RAG_MODE = 'server'; py -3.11 -m uvicorn app:app --app-dir src/rag/service --host 127.0.0.1 --port 8000

# 2. Agent service (port 8002)
cd ai-service; py -3.11 -m uvicorn src.agents.jewelry_3d.agent:app --host 127.0.0.1 --port 8002 --log-level info

# 3. Backend (port 5000)
cd BackEnd; npm.cmd run dev

# 4. Frontend (port 3000)
cd FrontEnd\shecraft-frontend; npm.cmd start
```

Check that everything is up:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8002/health
Invoke-RestMethod http://localhost:5000/api/chat/health
Invoke-RestMethod http://localhost:5000/api/health/db
```

Then open http://localhost:3000 and click **Ask SheCraft**.

- Without Docker, start the RAG service with `$env:RAG_MODE = 'local'` and `requirements-local.txt`. Local mode indexes the PDFs in memory and answers with text only (no images).
- If Blender is not in its default install folder, set `$env:BLENDER_PATH` to `blender.exe` in the backend terminal before starting it.

---

## Using Ask SheCraft

Example messages:

| Message | Path through the agents |
|---|---|
| `i want an aurora ring` | Requirements → options panel for each choice → 3D preview when complete |
| `I want a silver Celeste Solitaire ring, 14 mm inner diameter, with a Kentucky princess cut sapphire` | Requirements → 3D agent → validation → preview, in one turn |
| `What is the hardness of sapphire?` | RAG agent, cited text answer |
| `Show me a picture of amethyst` | RAG agent, image answer (server mode) |
| `Which metals are available?` | Database agent, live SQL |

Customers can answer by clicking an option or typing (for example `celestial` for Celeste Solitaire, or `14 mm` for the inner diameter). Preview links last one hour or until the backend restarts.

---

## Changing builder options

The assistant's questions and options come from MySQL, not from code:

- **Builder rules** (styles, sizes, stone counts, which fields to ask) are defined in `FrontEnd/shecraft-frontend/src/config/jewelryOptions.json` and written to the `design_catalog_rule` table by `npm run seed:design-catalog`.
- **Available stones, colors and cuts** come from the `stone` table (in-stock rows only).
- **Per-gem color limits:** `color_options` in `jewelryOptions.json` restricts which in-stock colors are offered for a gem. For example, sapphire offers `blue`, `Traditional`, `Kentucky` and `Pink`. Other rows stay in the database but are not offered.

After editing `jewelryOptions.json`, run `npm run seed:design-catalog` from `BackEnd`.

---

## Logs and demo mode

- Agent service: terminal and `ai-service/logs/shecraft-agents.log`
- RAG service: terminal and `ai-service/logs/shecraft-rag-agents.log`
- Backend: terminal (chat routing, Blender output, errors)

To show the full workflow (for example in a demo), add `SHECRAFT_DEMO_LOG=1` to `ai-service/.env` and restart the agent service. Each event is then logged on one labeled line:

| Tag | Shows |
|---|---|
| `TURN`, `CHECKPOINT` | Each customer turn; state loaded from and saved to the checkpointer |
| `NODE`, `STATE` | Each graph node that runs and the state fields it updated |
| `ROUTE` | Each conditional edge and why it was taken |
| `MESSAGE` | `SystemMessage`, `HumanMessage`, `AIMessage` (with tool calls) and `ToolMessage`, in order |
| `TOOL` | Each tool execution and its duration |
| `RAG` | The vector search: store, embedding model, hits and similarity scores |
| `STRUCTURED` | Each agent's validated Pydantic output |

Follow only the timeline:

```powershell
Get-Content ai-service\logs\shecraft-agents.log -Wait -Tail 0 | Select-String "DEMO|db_agent.sql"
```

---

## Tests

```powershell
# AI service
cd ai-service
py -3.11 -m pytest tests

# Backend
node --test .\BackEnd\test

# Frontend
cd FrontEnd\shecraft-frontend
npm.cmd test -- --watchAll=false
```

---

## API routes

Base URL: `http://localhost:5000/api`

| Route | Description |
|---|---|
| `/auth` | Sign up and log in |
| `/customers` | Customers |
| `/designers` | Designers |
| `/accessories` | Accessories |
| `/accessory-instance` | Custom accessory builds |
| `/orders` | Orders |
| `/charms` | Charms |
| `/materials` | Materials |
| `/stones` | Stones |
| `/design-catalog` | Builder rules and in-stock options; `/visual-options` returns option images |
| `/chat` | Ask SheCraft (streamed), saved conversations, 3D models, `/health` |
| `/health/db` | Database health check |

Static images are served from `BackEnd/shecraft-backend/public/images`, for example `http://localhost:5000/images/Charms/colorful/A001.jpg`.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| "The jewelry assistant is temporarily unavailable" on image questions | The RAG service is in local mode or Qdrant is down. Start Docker, run `docker compose up -d qdrant`, and start the RAG service with `RAG_MODE=server`. |
| `429 RESOURCE_EXHAUSTED` in the agent log | The Gemini API quota is used up; wait or use another key. |
| The assistant asks for a stone count on a solitaire, or shows no color pictures | The builder rules are outdated. Run `npm run seed:design-catalog` from `BackEnd`. |
| "A chat rename could not be saved to the server" | The chat history table is missing. Run `npm run db:migrate:chat-history` from `BackEnd`. |
| No 3D preview | Check that Blender is installed or set `BLENDER_PATH`, then check the backend terminal. |
| Frontend cannot reach the backend | Check both are running (ports 3000 and 5000) and `REACT_APP_API_URL` is set. |
| Database errors | Check MySQL is running and the credentials in `BackEnd/.env`. |
| Images not loading | Check the files exist in `public/images` and database paths start with `/images/`. |

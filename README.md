# SheCraft 💍✨
## Full-Stack Jewelry Web Application

SheCraft is a full-stack jewelry web application built with modern web technologies.

---
## Contributors 
- **Lana Fliti** — [@Lana-fl](https://github.com/Lana-fl)
- **Michelle Baalbaky** — [@michelle-baalbaky](https://github.com/michelle-baalbaky)
- **Rajaa Ghanem** — [@RDGH5825825](https://github.com/RDGH5825825)

## Live Development Ports 🌐
- **Frontend:** http://localhost:3000
- **Backend:** http://localhost:5000
- **Database:** MySQL (`jewelry`)
- **Images:** http://localhost:5000/images/...

---

## 📚 Table of Contents
- [Project Structure](#project-structure)
- [Tech Stack](#tech-stack)
- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [Database Setup](#database-setup)
- [Backend Setup (Port 5000)](#backend-setup-port-5000)
- [Frontend Setup (Port 3000)](#frontend-setup-port-3000)
- [Environment Variables](#environment-variables)
- [API Routes](#api-routes)
- [Static Images](#static-images)
- [Health Check](#health-check)
- [Troubleshooting](#troubleshooting)
- [Contributors](#contributors)

---

## Project Structure📁 


```text
DB_SHECRAFT/
├─ BackEnd/
│  ├─ shecraft-backend/
│  │  ├─ controllers/
│  │  ├─ models/
│  │  ├─ routes/
│  │  ├─ config/
│  │  ├─ middleware/
│  │  ├─ public/
│  │  │  └─ images/
│  │  ├─ app.js
│  │  └─ package.json
│  │
│  ├─ sql/
│  │  ├─ Database jewelry.sql
│  │  └─ Seed Data.sql
│  │
│  └─ .env (NOT committed)
│
└─ FrontEnd/
   └─ shecraft-frontend/
      ├─ src/
      │  ├─ api/
      │  ├─ context/
      │  ├─ hooks/
      │  └─ pages/
      └─ package.json
```

## Tech Stack🛠 
- **Frontend:** React
- **Backend:** Node.js, Express
- **Database:** MySQL (8+)
- **Security:** JWT Authentication
- **Other:** CORS enabled for `http://localhost:3000`

---

## Prerequisites✅
- Node.js (LTS)
- npm
- MySQL Server (running)

---

## Quick Start

### 1️⃣ Database
- Import schema
- Import seed data

### 2️⃣ Backend (Port 5000)

```bash
cd BackEnd
npm ci
npm run seed:design-catalog
npm run dev
```
Run the catalog setup once per database after importing the schema and seed data. It adds the builder rules used by Customer Requirements and preserves existing catalog rows on reruns.

### 3️⃣ Frontend (Port 3000)
```bash
cd FrontEnd/shecraft-frontend
npm install
npm start
```
## Database Setup🗄
SQL scripts location:

- BackEnd/sql/Database jewelry.sql
- BackEnd/sql/Seed Data.sql
  
  These scripts should be executed in mysql in order to create the database in mysql (using the mysql command line)
  you can run in mysql:
  ```bash
  SOURCE <your-path-where-put-the-project>/BackEnd/sql/Database jewelry.sql;
  ```

✔ Safe to rerun
✔ Uses ON DUPLICATE KEY UPDATE and INSERT IGNORE

DO NOTE: the database is initially empty in terms of customers and designers so you would need to populate it in terms of designers before ordering as a customer. 

## Backend Setup (Port 5000)🔌
Create a `.env` file in `BackEnd`, next to `package.json`.
```bash
env
PORT=5000
DB_HOST=localhost
DB_USER=root
DB_PASSWORD=your_password
DB_NAME=jewelry
JWT_SECRET=your_secret
```

Run the backend:

```bash
npm i
npm run dev
```
Backend URL:
http://localhost:5000

## Frontend Setup (Port 3000)🖥 

Be sure to have a .env file in shecraft-frontend with the following code
```bash
REACT_APP_API_URL=http://localhost:5000
VITE_API_URL=http://localhost:5000
```
Then run the following
```bash
cd FrontEnd/shecraft-frontend
npm install
npm start
```
Frontend URL:

http://localhost:3000
## Environment Variables🔐
❌ Never commit .env

✅ Use .env.example

### Optional Gemini provider

A Gemini key is optional. The project generates previews through the local inventory/component fallback even without an external provider.

1. Open Google AI Studio and create an API key.
2. Create `ai-service/.env` from `ai-service/.env.example`.
3. Set `GEMINI_API_KEY=<your-key>` and optionally `GEMINI_MODEL=gemini-3.5-flash-lite`. The service also accepts `GOOGLE_API_KEY`; a non-empty process environment setting takes precedence over `.env`, while an empty variable does not mask the file.
4. Restart the Python service.
5. Never paste the real key into chat, commit it, or share it in a screenshot or log.

The repository ignores `.env`, `.env.*`, and `ai-service/.env` while allowing `.env.example`.

## Ask SheCraft

### Generate a ring or bracelet

Install the Python dependencies once from an `ai-service` terminal. It needs Qdrant running with the text and image collections indexed, as described in [the RAG setup guide](ai-service/src/rag/README.md).

```powershell
Set-Location .\ai-service
py -3.11 -m pip install -r requirements.txt
```

Start the RAG API in its own terminal.

```powershell
Set-Location .\ai-service
$env:RAG_MODE = 'server'
py -m uvicorn app:app --app-dir src/rag/service --host 127.0.0.1 --port 8000 --reload
```

Start the LangGraph supervisor and its specialist agents in a second terminal.

```powershell
Set-Location .\ai-service
py -3.11 -m uvicorn src.agents.jewelry_3d.agent:app --host 127.0.0.1 --port 8002 --log-level info
```

In a **VS Code PowerShell terminal at the Jewelry repository root**, start Express or restart the existing process to load the new routes.

```powershell
Set-Location .\BackEnd
npm.cmd run dev
```

In a second terminal from **Jewelry**, run `cd .\FrontEnd\shecraft-frontend` then `npm.cmd start`. Open `http://localhost:3000`, click **Ask SheCraft**, and try **Generate a gold sapphire ring**, **I want a silver necklace under $150**, **What charms can I choose?**, **How do I clean pearls?**, **Show me a picture of moonstone**, or **Explain moonstone's blue flash and show me a picture**. The supervisor routes immediate previews to the 3D specialist, storefront design briefs to Requirements, factual questions to RAG, and live catalog questions to the database specialist. The chat streams agent and tool activity while the request runs. RAG requests can return text only, images only, or both. Express generates a GLB with Blender for supported designs and the chat links to a rotatable preview.

Express checks the Windows Blender installation folder and the `PATH`. For a custom installation, set `$env:BLENDER_PATH` to the full path of `blender.exe` in the Express terminal before you start it. Generated previews live in the server's bounded cache for up to an hour.

The Express terminal logs request IDs, routing, Blender output, exports, and errors. The 3D agent writes agent, node, model, and tool lifecycle logs to `ai-service/logs/shecraft-agents.log`; the RAG API uses `ai-service/logs/shecraft-rag-agents.log`. Both Python logs also appear in their service terminals. Match request IDs across Express and Python logs. You can also stream the progress events in PowerShell while Express is running.

```powershell
$body = @{question = 'Generate a gold sapphire ring'} | ConvertTo-Json -Compress
$body | curl.exe -N http://localhost:5000/api/chat -H 'Content-Type: application/json' -H 'Accept: application/x-ndjson' --data-binary '@-'
```

The supervisor service lives at [ai-service/src/agents/jewelry_3d/agent.py](ai-service/src/agents/jewelry_3d/agent.py). Its health endpoint is `http://127.0.0.1:8002/health`, and Express streams activity from `/v1/assistant/chat/stream` (`/v1/assistant/chat` and `/v1/3d/configure` remain JSON compatibility endpoints). Follow the same request ID through Express, supervisor routing, specialist nodes, tool/model lifecycle entries, and Blender events.

### Live jewelry catalog and inventory questions

The supervisor can route questions about current jewelry products, materials, and stock to a read-only SQL specialist. The Database ReAct agent receives the approved jewelry schema in its system prompt, proposes a query from that schema, and calls a typed SQL tool. Code validates the query as one `SELECT` against the same approved tables and columns, caps the result size, and executes it in a read-only transaction. The answer is based only on returned rows. The approved schema is limited to catalog and inventory tables; the agent cannot write to the database or access customer, employee, supplier, order, or event records.

For local setup, configure `DB_AGENT_USER` and `DB_AGENT_PASSWORD` in `ai-service/.env`; connection settings can fall back to `DB_*` values from `BackEnd/.env`. For shared or deployed environments, create a separate MySQL account with `SELECT` permission only on approved tables; do not configure the chat agent with a MySQL root account. `DB_AGENT_MAX_ROWS` defaults to 500, and `DB_AGENT_QUERY_TIMEOUT_MS` bounds query work. If explicitly set, process environment variables take precedence over `ai-service/.env`, which takes precedence over `BackEnd/.env`. The deterministic backend models still handle normal application transactions such as orders and inventory updates; the conversational SQL agent is for read-only questions.

The [supervisor](ai-service/src/agents/supervisor/supervisor.py) routes requests to the [3D specialist](ai-service/src/agents/jewelry_3d/agent.py), [RAG specialist](ai-service/src/agents/rag_agent/agent.py), [read-only database specialist](ai-service/src/agents/db_agent/agent.py), or [customer requirements specialist](ai-service/src/agents/requirements_agent/agent.py) through the [LangGraph](ai-service/src/agents/supervisor/graph.py). The requirements specialist keeps a structured customer brief across turns, checks required fields and consistency, and looks up verified storefront options. An input guard checks message size, control characters, and clearly unsafe out-of-scope requests before routing. Specialist results pass through domain validation and an output guard, which bounds answer/source sizes, checks for credential or raw SQL leakage, validates citation fields, and removes raw tool arguments/results from returned traces. These deterministic checks are defense in depth; they are not a complete prompt-injection detector. The graph uses an in-memory checkpointer keyed by conversation thread ID; checkpoints last only for the lifetime of the Python process.

Customer Requirements logs its model and tool calls and a brief summary to `ai-service/logs/shecraft-agents.log` through the shared rotating logger. Search for the request ID to follow a single conversation turn or `event=requirements.brief.completed` to see readiness and counts. The summary omits the customer's message and preference values. Set `AGENT_LOG_PATH` to change the file path.


The 3D service writes timestamped entries to its terminal and `ai-service/logs/shecraft-agents.log`; the RAG service writes to `ai-service/logs/shecraft-rag-agents.log`. Set `AGENT_LOG_PATH` or `RAG_AGENT_LOG_PATH` in `ai-service/.env` to change them. From the repository root, follow the 3D log with PowerShell.

```powershell
Get-Content .\ai-service\logs\shecraft-agents.log -Tail 30 -Wait
```

### Run jewelry knowledge questions locally

From the **Jewelry** folder in a new PowerShell terminal, start the local knowledge service. It indexes the repository PDFs in an in-process Qdrant collection on startup. Add `GEMINI_API_KEY` to `ai-service/.env` and restart the service to use Gemini for answers based on those passages. When Gemini is unavailable, local mode returns matching passages with page citations.

```powershell
Set-Location .\ai-service
$python = (Get-Command py.exe -ErrorAction SilentlyContinue).Source
if (-not $python) { throw "Install Python 3.11 and the Windows Python launcher first." }
& $python -3.11 -m pip install -r requirements-local.txt
$env:RAG_MODE = 'local'
& $python -3.11 -m uvicorn app:app --app-dir src/rag/service --host 127.0.0.1 --port 8000 --log-level info
```

Keep that terminal open and ask **How do I measure my ring size?** or **What is the birthstone for May?** in either chat. Run `Invoke-RestMethod http://127.0.0.1:8000/health` from another PowerShell terminal to see the number of indexed PDFs and the active answer mode.

The supervisor reports provider configuration at `http://127.0.0.1:8002/health`.

### Enable the full Docker-backed RAG service

With [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/) running, start Qdrant from PowerShell. Use `docker start jewelry-qdrant` if the named container already exists.

```powershell
docker info
docker run -d --name jewelry-qdrant --restart unless-stopped -p 127.0.0.1:6333:6333 -p 127.0.0.1:6334:6334 -v jewelry_qdrant_storage:/qdrant/storage qdrant/qdrant
Invoke-RestMethod http://127.0.0.1:6333/collections
```

To follow the container logs from another terminal, run `docker logs -f jewelry-qdrant`.

From **Jewelry**, prepare the Python environment and index the PDFs. On a fresh machine this downloads the embedding models. Run the indexing step again when the documents change or when you start with an empty Qdrant volume.

```powershell
Set-Location .\ai-service
py -3.11 -m pip install -r requirements.txt
py -3.11 -u .\src\rag\scripts\pipeline.py
```

Save your `GEMINI_API_KEY` in `ai-service/.env`. From **ai-service**, run the Python server in its own terminal and keep it open.

```powershell
$env:RAG_MODE = 'server'
py -3.11 -m uvicorn app:app --app-dir src/rag/service --host 127.0.0.1 --port 8000 --log-level info
```

From another terminal, run `Invoke-RestMethod http://127.0.0.1:8000/health` and `Invoke-RestMethod http://localhost:5000/api/chat/health`. Ask **How do I measure my ring size?** when both report ready.

The RAG agent defaults to `http://127.0.0.1:8000`; set `RAG_SERVICE_URL` in `ai-service/.env` if that API uses another URL. Express health checks and the standalone guides widget use `RAG_API_URL` in `BackEnd/.env`, and the frontend uses `REACT_APP_RAG_API_URL` to load retrieved image files. Restart the affected services after changing these values.

## Standalone 3D ring demo

Run the 3D checks from the repository root.

```powershell
node --test .\BackEnd\test\jewelryPreview.test.js
node .\tools\test-3d-http.cjs
```

The HTTP test generates seven Blender models, loads each through Three.js, checks materials and finite geometry, and verifies the two-worker limit with three simultaneous requests. Run it with MySQL and the 3D agent running. The unit tests cover invalid questions, missing previews, unavailable services, missing Blender, and cancellation before export.

To run the 3D tests in local mode with Gemini or Ollama configured, set `$env:THREE_D_LOCAL_ONLY = '1'` in the 3D agent terminal before starting it. Its health endpoint reports `llm_configured: false` in this mode.

For a tennis design, Ask SheCraft collects the metal, diamond color, stone count, and ring size or bracelet diameter before asking for confirmation. Follow-up changes retain the other choices. Choose **Generate it** after reviewing the summary. Tennis previews support 8–32 stones, diamond colors white/pink/blue/yellow/green, and US ring sizes 3–13 in half-size increments. Sizes are preview dimensions.

Run `node .\tools\test-design-conversation.cjs` from the repository root to verify a complete conversation that creates a 20-stone pink-diamond tennis ring, then revises it to 28 blue diamonds. The test loads both exported GLBs and checks the stone counts, colors, and positions.

The 3D Configuration Agent uses a LangGraph supervisor and a LangChain ReAct loop when a provider is available. The local fallback reads the same MySQL inventory and [component manifest](BackEnd/data/component_manifest.json). The planner requires approved component IDs, and Blender applies the planned materials to the generated model. Blender uses fixed geometry templates and supports a finite set of cuts, materials, and dimensions.

Run `py -3.11 .\ai-service\test_3d_local_fallback.py` from the repository root to test local routing, approved component selection, and rejection of unsupported dimensions.

Terminal logs contain request IDs, validation, Blender output, export size, completion, cancellation, and errors. Chat reports actual execution stages. Preview links expire after one hour or a backend restart. Remote verification requires the deployed host's URL and runtime access.

On a machine with Docker Desktop running, use the Compose configuration from the repository root.

```powershell
docker compose config
docker compose up -d qdrant
docker compose ps
docker compose logs -f qdrant
```

Compose uses the named volume `jewelry_qdrant_storage`. Use `RAG_MODE=server` and the full RAG setup above to connect to Docker. The `local` mode uses an in-process Qdrant collection.

The demo uses a Blender-generated gold band, four-prong setting, and faceted sapphire. The generator works in millimeters and exports a meter-scale GLB with gold and sapphire PBR materials. The storefront loads the GLB directly and provides orbit, zoom, reset, and auto-rotate. The demo runs independently of Express, MySQL, and the AI service.

In a **VS Code PowerShell terminal at the repository root**, locate Blender, regenerate the model, and verify it by importing the exported GLB into a clean Blender scene.

```powershell
$blender = (Get-Command blender.exe -ErrorAction SilentlyContinue).Source
if (-not $blender) {
    $blender = 'C:\Program Files\Blender Foundation\Blender 5.0\blender.exe'
}
& $blender --version
& $blender --background --factory-startup --python-exit-code 1 --python .\tools\generate-sapphire-ring.py
& $blender --background --factory-startup --python-exit-code 1 --python .\tools\test-sapphire-ring.py
Get-Item .\FrontEnd\shecraft-frontend\public\models\gold-sapphire-ring.glb
```

If your Blender is installed elsewhere, set `$blender` to the full path to `blender.exe`. The scripts use Blender's bundled Python.

In a **second PowerShell terminal at the repository root**, start the existing frontend.

```powershell
node --version
npm.cmd --version
Set-Location .\FrontEnd\shecraft-frontend
npm.cmd ci
npm.cmd start
```

Open `http://localhost:3000/rings/sapphire-preview`, or select **View the gold & sapphire ring in 3D** from **Rings**. To verify the storefront, run `npm.cmd test -- --watchAll=false --runInBand` and `npm.cmd run build` from `FrontEnd/shecraft-frontend`.

## API Routes🔗
Base URL:
## 🔗 API Routes

**Base URL:**  
`http://localhost:5000/api`

| Route                     | Description                |
|---------------------------|----------------------------|
| `/api/auth`               | Authentication             |
| `/api/customers`          | Customers                  |
| `/api/accessories`        | Accessories                |
| `/api/orders`             | Orders                     |
| `/api/designers`          | Designers                  |
| `/api/charms`             | Charms                     |
| `/api/materials`          | Materials                  |
| `/api/stones`             | Stones                     |
| `/api/accessory-instance` | Custom accessory builds    |

## Static Images🖼 
Images are served from:

```swift
BackEnd/shecraft-backend/public/images
```
Example:

```bash
http://localhost:5000/images/Charms/colorful/A001.jpg
```
## Health Check
### Endpoint
```http
GET http://localhost:5000/api/health/db
```

Response:

```json
{ "db": "up" }
```
## Troubleshooting🧯

#### Frontend cannot reach backend
- Backend running on port 5000
- Frontend running on port 3000
- Correct API base URL
- CORS enabled

#### Database errors
- MySQL server running
- Correct .env credentials
- Schema imported successfully

#### Images not loading
- Images exist in ```bash public/images```
- Database paths start with ```bash /images/ ```


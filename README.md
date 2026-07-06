# 🧠 LifeOS — Autonomous AI Executive Assistant

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)

A production-ready Telegram AI agent that manages your calendar, goals, and health. Talks to Google APIs, remembers context across sessions, and never takes destructive actions without your explicit confirmation.

---

## Features

**Multi-agent orchestration** — Core Agent, Strategist, and Health Coach collaborate under a routing layer. Each has its own YAML system prompt and Pydantic-enforced tool schemas.

**Semantic memory (RAG)** — ChromaDB stores past interactions and user facts by vector embedding. The agent recalls relevant context semantically, plus compresses old history automatically to stay within context limits.

**Human-in-the-Loop safety** — Destructive operations (event/task deletion) are never executed directly. They are queued to SQLite and require explicit Telegram Inline Keyboard confirmation.

**Dynamic tool routing** — Tools are assembled per-request based on classified intent (calendar, health, tasks, strategy). Only the relevant subset is sent to the LLM instead of the full 20+ tool list, significantly reducing token usage per call.

**Biometric-aware Health Coach** — Tracks height, weight, and BMI. Dynamically calculates a per-day calorie budget. Also acts as a red-team critic: it audits Strategist plans for health risks before they are presented to the user.

**Selective memory management** — The agent can save categorized user facts, edit or delete individual facts by ID, and wipe all memories related to a topic (e.g., when a goal is abandoned).

**Calendar & Tasks integration** — Full Google Calendar and Google Tasks CRUD, including subtasks and task moving. Before every response the agent pulls today's events and injects current time-of-day (morning / evening / night) into its context.

**LLM-as-a-Judge evaluation** — CI/CD quality gate that scores agent responses against a golden dataset using a separate judge LLM. Fails the build if any test case does not meet the quality threshold.

**Proactive scheduling** — APScheduler triggers reminders and recurring agent self-wakeups via cron. The agent can schedule its own follow-up check-ins mid-conversation.

---

## Demos

| | |
|---|---|
| Computer vision nutrition logging — photo → macros → Google Fit | <img src="./docs/assets/demo_nutrition.gif" width="320" alt="Nutrition demo"/> |
| Human-in-the-Loop safety confirmation flow | <img src="./docs/assets/demo_hitl.gif" width="320" alt="HitL demo"/> |
| Strategic planner — goal → structured monthly roadmap | <img src="./docs/assets/demo_strategist.gif" width="320" alt="Strategist demo"/> |

---

## Architecture

```mermaid
graph TD
    User["Telegram User"]

    subgraph Interface["Interface Layer"]
        Bot["Aiogram Dispatcher"]
        Mid["Auth & Rate-limit Middlewares"]
        Bot --> Mid
    end

    subgraph Core["Application Core (DI Container)"]
        CA["Core Agent — Intent Router"]
        Strat["Strategist Agent"]
        Health["Health Coach Agent"]
        CA --> Strat
        CA --> Health
    end

    subgraph Safety["Execution & Safety"]
        HitL{"HitL Queue"}
        Exec["Tool Executor"]
        Jobs["APScheduler"]
        CA -->|"propose"| HitL
        HitL -->|"approved"| Exec
        Jobs --> CA
    end

    subgraph Data["Data Layer"]
        DB[("SQLite + ChromaDB")]
        GAPI["Google APIs (OAuth2)"]
    end

    User <-->|"text / voice / photo"| Bot
    Mid --> CA
    CA <--> DB
    Exec <--> GAPI
```

---

## Stack

| Layer | Technology |
|---|---|
| AI / Agents | OpenRouter API, `instructor`, ChromaDB |
| Bot | `aiogram 3.x` |
| Database | `SQLAlchemy 2.0` async, `aiosqlite`, `Alembic` |
| Google | Calendar, Tasks, Fit — `google-api-python-client` + OAuth2 |
| Scheduling | `APScheduler` (SQLite job store) |
| Audio / Vision | `pydub`, `ffmpeg`, Gemini vision (via OpenRouter) |
| Infra | Docker, Docker Compose, GitHub Actions |
| Testing | `pytest`, `pytest-asyncio`, LLM-as-a-Judge |

---

## Quick Start

Clone the repo and choose one of the run options below.

- Using a virtualenv (recommended for development):

```powershell
git clone https://github.com/mirendex/superhuman_agent.git
cd superhuman_agent
python -m venv .venv
.venv\Scripts\Activate.ps1        # PowerShell
# or: .venv\Scripts\activate.bat  # cmd.exe
pip install -r requirements.txt
cp .env.example .env                # fill tokens and Google OAuth credentials
".venv\Scripts\python.exe" main.py  # run bot locally (or use docker below)
```

- Using Docker (recommended for quick demo / CI):

```bash
docker-compose up --build -d
```

Then send `/auth` to your bot in Telegram to connect your Google account.

---

## Testing

Run tests using the virtualenv python to avoid issues with paths that contain spaces (Windows):

```powershell
.venv\Scripts\python.exe -m pytest tests/ -q
```

Run the evaluation (LLM-as-a-Judge) separately — it requires an OpenRouter API key in the environment:

```powershell
".venv\Scripts\python.exe" tests/evaluation/run_evals.py
```

Tips:
- If PowerShell complains about script execution policy, run: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned`.
- For CI and Docker, the same test commands work inside the container; prefer Docker for reproducible environments.

---

## Project Structure

```
superhuman_agent/
├── main.py                 # entry point
├── src/
│   ├── agents/             # Core, Strategist, Health Coach
│   ├── handlers/           # Telegram handlers
│   ├── services/           # business logic
│   ├── tools/              # LLM-callable tools + HitL layer
│   ├── database/           # models, repositories, RAG memory
│   ├── infrastructure/     # DI container, middlewares, OAuth
│   ├── prompts/            # YAML system prompts
│   └── utils/
├── tests/
│   ├── evaluation/         # golden dataset + judge pipeline
│   ├── agents/
│   └── database/
├── alembic/
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

---

MIT © 2026

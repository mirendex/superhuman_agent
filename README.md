# 🧠 LifeOS: Autonomous AI Executive Assistant

[![CI/CD Pipeline](https://github.com/popa098/superhuman_agent/actions/workflows/deploy.yml/badge.svg)](https://github.com/popa098/superhuman_agent/actions)
[![Agent Quality Gate](https://github.com/popa098/superhuman_agent/actions/workflows/agent_quality.yml/badge.svg)](https://github.com/popa098/superhuman_agent/actions)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)

**LifeOS** is a production-ready, autonomous AI assistant deeply integrated into the Google ecosystem (Calendar, Tasks, Fit). It acts as a personal Chief of Staff, Strategist, and Health Coach.

Unlike standard chatbots, LifeOS features **proactive background jobs**, **semantic memory (RAG)**, and a strict **Human-in-the-Loop (HitL)** safety mechanism for destructive actions.

---

## ✨ Key Engineering Highlights

To ensure enterprise-grade reliability and maintainability, this project implements:

- 🏛 **Clean Architecture & Dependency Injection:** Decoupled layers (Handlers, Services, Repositories, Agents) managed by a central DI `ServiceContainer`.
- 🧠 **Agentic AI & RAG:** Multi-agent orchestration (Core Agent, Strategist, Health Coach) backed by **ChromaDB** for semantic long-term memory.
- 🛡️ **Human-in-the-Loop (HitL) & Safety:** Strict guardrails. Destructive tools (e.g., deleting events/tasks) are intercepted, drafted to an async **SQLite** DB, and require explicit Telegram Inline Keyboard confirmation.
- 🧪 **LLM-as-a-Judge Evaluation Pipeline:** Automated quality gates in CI/CD evaluating the agent's reasoning, tool selection, and safety compliance against a golden dataset.
- ⚡ **Fully Asynchronous:** Built on `aiogram 3.x`, `aiosqlite`, and `SQLAlchemy 2.0`.

---

## 📸 See it in Action

### 1. Computer Vision Nutrition Logging
*Seamlessly extracts macros from photos and syncs with Google Fit via OAuth2.*
<br>
<img src="./docs/assets/demo_nutrition.gif" width="400" alt="Nutrition Logging Demo"/>

### 2. Human-in-the-Loop (Safety Guardrails)
*The Agent is prohibited from executing sensitive actions without user confirmation.*
<br>
<img src="./docs/assets/demo_hitl.gif" width="400" alt="HitL Demo"/>

### 3. Strategic Planner (State Machine & Structured Outputs)
*Demonstrates a multi-step planning flow. Uses `instructor` to enforce strict Pydantic JSON schemas, breaking down vague goals into actionable, monthly roadmaps.*
<br>
<img src="./docs/assets/demo_strategist.gif" width="400" alt="Strategist Demo"/>

---

## 📐 System Architecture

```mermaid
graph TD
    %% Actors
    User[📱 User / Telegram]

    %% Bot Layer
    subgraph "Telegram Interface Layer"
        Bot[🤖 Aiogram Dispatcher]
        Mid[🛡️ Middlewares\nAuth & Rate Limits]
        Bot --> Mid
    end

    %% Core Application
    subgraph "Application Core (DI Container)"
        Core[🧠 Core Agent\nIntent Classifier]
        Strat[🎯 Strategist Agent]
        Health[🍏 Health Coach Agent]

        Core --> Strat
        Core --> Health
    end

    %% Tools & Safety
    subgraph "Execution & Safety Layer"
        HitL{⚠️ HitL Queue\nPending Actions}
        ToolExec[🛠️ Tool Executor]
        Jobs[⏰ APScheduler\nCron Jobs]

        Core -->|Proposes Action| HitL
        HitL -->|User Approves| ToolExec
        Jobs -->|Triggers| Core
    end

    %% Data & External
    subgraph "Data & APIs"
        Mem[(🗄️ SQLite + ChromaDB\nMemory & RAG)]
        GAPI[🌐 Google APIs\nOAuth2]
    end

    %% Connections
    User <-->|Voice / Text / Photo| Bot
    Mid --> Core
    Core <--> Mem
    ToolExec <--> GAPI
```

---

## 🛠 Tech Stack

| Category | Technologies |
|---|---|
| **AI & LLMs** | `openai`, `instructor` (Pydantic-validated structured outputs), `ChromaDB` |
| **Bot Framework** | `aiogram 3.x` (Async Telegram API) |
| **Database** | `SQLAlchemy 2.0` (Async), `aiosqlite`, `Alembic` (Migrations) |
| **Integrations** | `google-api-python-client`, `google-auth-oauthlib` |
| **Infrastructure** | Docker, Docker Compose, GitHub Actions |
| **Task Scheduling** | `APScheduler` (Persistent SQL job store) |
| **Audio** | `pydub` + `ffmpeg` (Voice message transcription) |

---

## 🚀 Quick Start (Local Development)

**1. Clone the repo & set up environment:**
```bash
git clone https://github.com/popa098/superhuman_agent.git
cd superhuman_agent
cp .env.example .env
```

**2. Fill in `.env`:**
Add your Telegram Bot Token, OpenAI/OpenRouter API Keys, and Google OAuth credentials (see `.env.example` for all required variables).

**3. Run via Docker:**
```bash
docker-compose up --build -d
```

**4. Authorize Google:**
Send `/auth` to your bot in Telegram to connect your Google Account.

---

## 🧪 Running Tests & Evaluation

```bash
# Unit & integration tests
pytest tests/ -v

# LLM-as-a-Judge evaluation pipeline (requires OPENROUTER_API_KEY)
python tests/evaluation/run_evals.py
```

The evaluation pipeline spins up an isolated agent instance with mocked Google APIs and scores each response against a curated `golden_dataset.json`.

---

## 📂 Project Structure

```
lifeos/
├── main.py                     # Entry point: bot, scheduler, DI wiring
├── src/
│   ├── agents/                 # Core Agent, Strategist, Health Coach
│   ├── handlers/               # Telegram message/callback handlers
│   ├── services/               # Business logic (nutrition, planning, auth…)
│   ├── tools/                  # LLM-callable tools with HitL safety layer
│   ├── database/               # SQLAlchemy models, repositories, memory
│   ├── infrastructure/         # DI Container, middlewares, Google auth
│   ├── prompts/                # YAML system prompts for each agent
│   └── utils/                  # Logger, formatting, structured LLM client
├── tests/
│   ├── evaluation/             # LLM-as-a-Judge pipeline + golden dataset
│   ├── agents/                 # Agent reasoning & tool selection tests
│   └── database/               # Repository & memory layer tests
├── alembic/                    # Database migration scripts
├── docs/
│   ├── ARCHITECTURE.md         # Architecture Decision Records (ADR)
│   └── assets/                 # Demo GIFs
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

---

## 🔒 Security Notes

- All OAuth2 tokens are persistently stored in an isolated database table, managed by SQLAlchemy, and never exposed in logs or UI.
- The `ALLOWED_USER_ID` env var enforces single-user access at the middleware level.
- No secrets, tokens, or PII are logged at any log level. See `src/utils/logger.py`.

---

## 📄 License

MIT © 2026 — See [LICENSE](LICENSE) for details.

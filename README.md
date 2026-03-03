# 🧠 LifeOS — Autonomous AI Executive Assistant

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)

A production-ready Telegram AI agent that manages your calendar, goals, and health. Talks to Google APIs, remembers context across sessions, and never takes destructive actions without your explicit confirmation.

---

## Features

**Multi-agent orchestration** — Three specialized agents (Core, Strategist, Health Coach) collaborate under a single routing layer. Each has its own YAML system prompt and Pydantic-enforced tool schemas.

**Semantic memory (RAG)** — ChromaDB stores and retrieves past interactions by meaning, not keywords. The agent recalls relevant context from thousands of prior messages.

**Human-in-the-Loop safety** — Destructive operations (event deletion, task removal) are never executed directly. They are queued to SQLite and require explicit Telegram Inline Keyboard confirmation.

**LLM-as-a-Judge evaluation** — CI/CD quality gate that scores agent responses against a golden dataset using a separate judge LLM. Fails the build on regression.

**Proactive scheduling** — APScheduler triggers daily check-ins, reminders, and health summaries without any user prompt.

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

```bash
git clone https://github.com/popa098/superhuman_agent.git
cd superhuman_agent
cp .env.example .env          # add Telegram token, OpenRouter key, Google OAuth creds
docker-compose up --build -d
```

Then send `/auth` to your bot to connect your Google account.

---

## Testing

```bash
pytest tests/ -v                              # unit & integration
python tests/evaluation/run_evals.py          # LLM-as-a-Judge (requires OPENROUTER_API_KEY)
```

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

<div align="center">

# LifeOS

**A personal AI assistant in Telegram for your calendar, goals and health.**

Built on Google Calendar, Tasks and Fit. Every change it wants to make is shown as a preview and waits for your tap.

[![Agent Quality Gate](https://github.com/mirendex/superhuman_agent/actions/workflows/agent_quality.yml/badge.svg)](https://github.com/mirendex/superhuman_agent/actions/workflows/agent_quality.yml)
[![Python 3.11](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![aiogram 3](https://img.shields.io/badge/aiogram-3.x-26A5E4?logo=telegram&logoColor=white)](https://docs.aiogram.dev/)
[![ChromaDB](https://img.shields.io/badge/memory-ChromaDB-FF6446)](https://www.trychroma.com/)
[![Docker](https://img.shields.io/badge/run-Docker-2496ED?logo=docker&logoColor=white)](./docker-compose.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](./LICENSE)

[What it does](#what-it-does) ·
[Architecture](#architecture) ·
[Safety](#safety-nothing-changes-without-your-tap) ·
[Quality gate](#quality-gate-llm-as-a-judge-in-ci) ·
[Stack](#stack) ·
[Run it](#run-it)

</div>

<br/>

<table>
  <tr>
    <th align="center">Food photo to macros, logged to Google Fit</th>
    <th align="center">Confirm before any calendar change</th>
    <th align="center">Goal to monthly plan</th>
  </tr>
  <tr>
    <td align="center"><img src="./docs/assets/demo_nutrition.gif" width="250" alt="Nutrition logging demo"/></td>
    <td align="center"><img src="./docs/assets/demo_hitl.gif" width="250" alt="Human-in-the-loop demo"/></td>
    <td align="center"><img src="./docs/assets/demo_strategist.gif" width="250" alt="Strategist demo"/></td>
  </tr>
</table>

## At a glance

| | |
|---|---|
| **3 agents** | Core agent, Strategist, Health Coach as plan critic |
| **30+ tools** | Loaded per intent, not all at once |
| **10 write tools behind approval** | Dry-run preview, then Confirm or Cancel in Telegram |
| **LLM-as-a-Judge in CI** | Golden dataset runs on every push and PR to `main` |
| **~190 tests** | pytest for agents, repositories, services, tools |

## What it does

- **Calendar and tasks.** Create, move, shift and batch-reschedule Google Calendar events; full Google Tasks support including subtasks. Finds free slots and checks overlaps before booking.
- **Goal planning.** A dedicated Strategist agent turns a goal into a goal tree, a phased roadmap and a first-month plan through a short interview.
- **Health.** Steps, sleep, resting heart rate against a personal 7-day baseline, HRV (RMSSD) and a daily energy score from Google Fit. BMI-based daily calorie budget.
- **Nutrition from photos.** Send a photo of a meal, get macros back, logged to Google Fit.
- **Voice messages.** Transcribed and handled like text.
- **Memory.** Saves facts about you, finds them again by meaning, and lets you edit, delete or forget a whole topic.
- **Proactive check-ins.** Morning motivation, evening review at your chosen time, weekly and monthly reviews, a weekly burnout check. The agent can also schedule its own follow-up mid-conversation.

## Architecture

```mermaid
flowchart TD
    U["Telegram user<br/>text / voice / photo"] --> B["aiogram dispatcher<br/>allow-list + logging middleware"]
    B --> G["Input guardrails"]
    G --> R["Intent classifier"]

    R -->|"NEW_GOAL or active planning"| S["Strategist agent"]
    R -->|"calendar, tasks, health,<br/>memory, notifications..."| C["Core agent<br/>tool loop, max 10 turns"]

    S -->|"audit every plan"| H["Health Coach agent"]
    C -->|"consult_health_specialist"| H

    C --> T["Tool executor"]
    T -->|"read-only tools"| API["Google Calendar / Tasks / Fit"]
    T -->|"write tools"| P[("Pending actions<br/>SQLite")]
    P -->|"user taps Confirm"| T

    C <--> M[("Memory<br/>SQLite + ChromaDB")]
    J["APScheduler jobs"] -->|"system wake-ups"| C
```

**Routing.** Every message is classified into an intent (`CALENDAR`, `TASKS`, `HEALTH`, `MEMORY`, `NOTIFICATIONS`, `STRATEGY_UPDATE`, `NEW_GOAL`, `CHAT`...). The core agent gets only the tool group for that intent instead of all 30+ tools, which cuts tool-description tokens per call by roughly 60 to 70 percent (`src/tools/definitions.py`).

**Agents.**
- *Core agent* (`src/agents/core_agent.py`) runs the tool-calling loop.
- *Strategist* (`src/agents/strategist.py`) is a four-phase state machine: interview, goal hierarchy, roadmap, monthly tactics. Each phase produces a Pydantic model through `instructor`, and the user approves or sends feedback before moving on.
- *Health Coach* (`src/agents/health_coach.py`) answers health questions and works as a critic: every monthly plan from the Strategist goes through `audit_plan`. If it is not approved, the Strategist regenerates the plan using the critique.

**Memory.** Facts are embedded (`text-embedding-3-small`) and stored in ChromaDB, with a SQLite + numpy fallback when ChromaDB is not installed. Before each reply the agent pulls the user profile, active goals, the last conversation summary and today's calendar. When history grows past a token limit (counted with `tiktoken`), it is summarized in the background after the reply is sent, so the user never waits for it.

## Safety: nothing changes without your tap

Ten write tools (create, update and delete events, batch and day shifts, create, update and delete tasks, subtasks, task moves) never run directly. The executor intercepts them:

```mermaid
sequenceDiagram
    participant A as Core agent
    participant E as Tool executor
    participant DB as Pending actions
    participant U as User
    participant G as Google API

    A->>E: create_calendar_event(args)
    E->>E: dry run, build preview
    E->>DB: save draft (dedup by args and batch)
    E-->>A: requires approval
    A-->>U: preview + Confirm / Cancel buttons
    U->>E: Confirm
    E->>G: execute with the saved args
```

Drafts from one turn form a batch. The user confirms or cancels each one, and once the whole batch is decided the agent gets the results and continues. Other guardrails in the loop:

- Telegram access limited to one `ALLOWED_USER_ID`.
- Keyword filter for prompt-injection phrases on input, PII redaction (emails, phone numbers) on output, HTML sanitization of everything sent to Telegram.
- Loop protection: a warning is injected when the same tool is called three times in one turn, a "you are stuck" prompt at turn 5, a hard stop at turn 10.
- A circuit breaker on repeated calendar deletions.
- Pydantic validation of tool arguments before any Google API call.

## Quality gate: LLM-as-a-Judge in CI

Every push and pull request to `main` runs `.github/workflows/agent_quality.yml`:

1. `flake8` for syntax errors and undefined names.
2. `tests/evaluation/run_evals.py` runs the real agent (with mocked scheduler and bot) on a golden dataset in `tests/evaluation/golden_dataset.json`. The cases cover tool calls, refusals, auth guidance without Google credentials and reminder handling.
3. A judge model scores each answer against the case criteria and returns JSON `{pass, reasoning}`. For write tools the agent only drafts the action, so the judge also gets those drafts from the approval queue with their exact arguments and checks what the agent actually tried to do, not just the reply text. If the judge is unavailable, a keyword-based heuristic judge gives the verdict instead.
4. The build fails if any case fails.

The judge model is set with `LLM_EVAL_MODEL_NAME`, so it can differ from the agent model.

Beyond the eval, `tests/` has about 190 pytest tests for agents, repositories, services, tools and utils.

## Stack

| Layer | Technology |
|---|---|
| LLM | OpenRouter (OpenAI-compatible API), `instructor` for structured outputs |
| Bot | `aiogram` 3 |
| Storage | SQLAlchemy 2.0 async, `aiosqlite`, Alembic migrations |
| Memory | ChromaDB, OpenAI embeddings, `tiktoken` |
| Google | Calendar, Tasks, Fit via `google-api-python-client` and OAuth2 |
| Scheduling | APScheduler with a SQLite job store |
| Media | Multimodal LLM for voice and food photos, `pydub` + `ffmpeg` |
| Prompts | YAML files with hot reload (`src/prompts/`) |
| Infra | Docker, Docker Compose, GitHub Actions |
| Tests | `pytest`, `pytest-asyncio`, LLM-as-a-Judge |

## Run it

You need a Telegram bot token, an OpenRouter (or OpenAI) API key and a Google OAuth client of type Desktop App. All settings are listed in [`.env.example`](./.env.example).

**Docker**

```bash
git clone https://github.com/mirendex/superhuman_agent.git
cd superhuman_agent
cp .env.example .env   # fill in tokens and Google OAuth credentials
docker compose up --build -d
```

**Local**

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python main.py
```

Then send `/auth` to the bot in Telegram to connect your Google account.

**Tests and evals**

```bash
python -m pytest tests/ -q
PYTHONPATH=. python tests/evaluation/run_evals.py   # needs OPENROUTER_API_KEY
```

## Project structure

```
superhuman_agent/
├── main.py                  # bot startup, scheduler, graceful shutdown
├── src/
│   ├── agents/              # core agent, strategist, health coach
│   ├── handlers/            # Telegram messages, media, commands, approval callbacks
│   ├── services/            # voice, nutrition photos, auth, tokens, planning
│   ├── tools/               # LLM tools, schemas, executor with the approval layer
│   ├── database/            # models, repositories, memory
│   ├── infrastructure/      # DI container, middlewares, guardrails, OAuth, vector store
│   ├── prompts/             # YAML system prompts
│   ├── jobs.py              # morning, evening, weekly, monthly and burnout jobs
│   └── utils/
├── tests/
│   ├── evaluation/          # golden dataset and judge pipeline
│   └── agents/ database/ services/ tools/ utils/
├── alembic/                 # migrations
├── .github/workflows/       # quality gate (lint + LLM-as-a-Judge)
├── Dockerfile
└── docker-compose.yml
```

## License

MIT, see [LICENSE](./LICENSE).

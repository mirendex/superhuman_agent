import asyncio
import os
import sys
import json
from dotenv import load_dotenv

# Add root directory to path for src imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Load environment variables
load_dotenv()

from src.database.memory import AgentMemory, UserFact
from src.infrastructure.vector_store import build_vector_store
from src.agents.core_agent import LifeOSAgent
from src.infrastructure.container import ServiceContainer  # <--- NEW IMPORT

# Terminal Colors
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
RESET = "\033[0m"
BOLD = "\033[1m"

async def inspect_what_agent_sees():
    print(f"{BOLD}🕵️‍♂️  AGENT CONTEXT INSPECTION (FULL DEBUG){RESET}\n")
    
    # 1. Initialize Memory
    memory = AgentMemory(vector_store_factory=build_vector_store)
    await memory.ensure_initialized()
    
    # 2. Initialize Container (Required for Dependency Injection)
    container = ServiceContainer()
    container.register_memory(memory)
    container.register_repositories(
        messages_repo=memory.messages_repo,
        profile_repo=memory.profile_repo,
        nutrition_repo=memory.nutrition_repo,
        facts_repo=memory.facts_repo,
        system_state_repo=memory.system_state_repo,
        pending_actions_repo=memory.pending_actions_repo,
        goals_repo=memory.goals_repo,
        reviews_repo=memory.reviews_repo,
        checkins_repo=memory.checkins_repo,
        token_service=memory.token_service,
    )
    
    # Register User ID/TZ from environment or defaults for debug
    user_id = os.getenv("ALLOWED_USER_ID", "DEBUG_USER")
    user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
    container.register_user(user_id, user_tz)
    
    # 3. Initialize Agent with Container
    agent = LifeOSAgent(container=container)
    container.register_core_agent(agent)
    
    # --- PART A: CHAT HISTORY ---
    print(f"{CYAN}📜 1. CHAT HISTORY (get_recent_history):{RESET}")
    print(f"   (Showing last 10 messages)\n")
    
    # Get last 10 messages
    history = await memory.messages_repo.get_recent_history(limit=10) 
    
    if not history:
        print(f"   {RED}(History is empty){RESET}")
    else:
        for i, msg in enumerate(history):
            role = msg.get('role', 'unknown').upper()
            content = msg.get('content', '')
            
            # Color based on role
            color = GREEN if role == 'USER' else YELLOW
            role_icon = "👤" if role == 'USER' else "🤖"
            
            print(f"{color}{BOLD}[{i+1}] {role_icon} {role}:{RESET}")
            print(f"{content}")
            print("-" * 40)
            
    # Count tokens
    hist_tokens = await memory.messages_repo.count_history_tokens(memory.token_service.count_tokens)
    print(f"\n   📊 Tokens in chat history: {BOLD}~{hist_tokens}{RESET}")

    # --- PART B: SYSTEM CONTEXT ---
    print(f"\n{CYAN}🌍 2. SYSTEM CONTEXT (PROMPT):{RESET}")
    print("   (What the agent sees BEFORE the history: profile, calendar, goals)\n")
    
    # Construct context
    context_str = await agent._construct_context()
    
    print(f"{BOLD}{'-'*20} START OF CONTEXT {'-'*20}{RESET}")
    print(context_str)
    print(f"{BOLD}{'-'*20} END OF CONTEXT {'-'*20}{RESET}")
    
    # Estimate context tokens
    ctx_tokens = memory.count_tokens(context_str)
    
    # --- PART C: MEMORY CHECK (TACTICS) ---
    print(f"\n{CYAN}🧠 3. MEMORY CHECK (STRATEGY & TACTICS):{RESET}")
    async with memory.async_session() as s:
        # Search for facts related to strategy or tactics
        from sqlalchemy import select
        stmt = select(UserFact).filter(
            (UserFact.category == "strategy_tactics") | 
            (UserFact.fact_text.like("%ACTIVE_TACTICS_JSON%"))
        )
        result = await s.execute(stmt)
        facts = result.scalars().all()
        
        if facts:
            for f in facts:
                print(f"   🔹 [ID: {f.id}] Category: {f.category}")
                print(f"      Text (preview): {f.fact_text[:150]}...")
        else:
            print(f"   {RED}❌ No strategy/tactics facts found.{RESET}")

    # --- SUMMARY ---
    total_tokens = hist_tokens + ctx_tokens
    print(f"\n{BOLD}Σ  TOTAL SENT TO LLM:{RESET} ~{total_tokens} tokens")
    
    # Limit warning
    if total_tokens > 10000:
        print(f"{RED}⚠️ WARNING: Context is very large! Might be expensive.{RESET}")
    elif total_tokens > 5000:
        print(f"{YELLOW}⚠️ Warning: Context is growing.{RESET}")
    else:
        print(f"{GREEN}✅ Context size is normal.{RESET}")

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(inspect_what_agent_sees())
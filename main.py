import os
import sys
from dotenv import load_dotenv
from src.agents.core_agent import LifeOSAgent
from colorama import init, Fore, Style

# Инициализация
load_dotenv()
init(autoreset=True)

def main():
    print(Fore.CYAN + "=== LifeOS Agent (Production Core) ===")
    
    # Проверка ключа
    if not os.getenv("GOOGLE_API_KEY"):
        print(Fore.RED + "CRITICAL: GOOGLE_API_KEY not found in .env")
        return

    # Проверка credentials для календаря
    if not os.path.exists("credentials.json"):
        print(Fore.RED + "CRITICAL: credentials.json not found! Download it from Google Cloud.")
        return

    try:
        # Инициализация агента
        agent = LifeOSAgent()
        print(Fore.GREEN + "System initialized. Ready.")
    except Exception as e:
        print(Fore.RED + f"Init failed: {e}")
        return

    # REPL Loop
    while True:
        try:
            user_input = input(Fore.YELLOW + "\nUser: ")
            if user_input.lower() in ["exit", "q"]:
                break
            
            print(Style.DIM + "Processing...")
            response = agent.process_request(user_input)
            print(Fore.CYAN + f"Agent: {response}")
            
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(Fore.RED + f"Runtime Error: {e}")

if __name__ == "__main__":
    main()
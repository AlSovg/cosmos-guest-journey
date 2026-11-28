"""CLI-чат с консьержем: python -m app.cli --room 412"""
import argparse
import json

from .agent import Concierge
from .llm import MODEL


def show_tool(name, arguments, result):
    print(f"  [tool] {name}({arguments}) -> {json.dumps(result, ensure_ascii=False)}")


def main():
    parser = argparse.ArgumentParser(description="ИИ-консьерж Cosmos Москва ВДНХ (CLI)")
    parser.add_argument("--room", required=True, help="номер комнаты гостя")
    room = parser.parse_args().room
    if not MODEL:
        raise SystemExit("Не задан LLM_MODEL: скопируйте .env.example в .env и заполните его.")
    bot = Concierge(room, on_tool=show_tool)
    print(f"Консьерж, номер {room}, модель {MODEL}. Пустая строка или Ctrl+C — выход.")
    while True:
        try:
            text = input("\nГость> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            break
        try:
            print("Консьерж>", bot.ask(text))
        except Exception as e:  # ошибки провайдера (ключ, модель, сеть) не роняют чат
            print(f"[ошибка LLM] {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()

"""OpenAI-совместимый клиент. Провайдер и модели задаются только в .env."""
import os
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

MODEL = os.getenv("LLM_MODEL", "")
MODEL_CHEAP = os.getenv("LLM_MODEL_CHEAP") or MODEL  # для разметки обращений (неделя 2)
EMBED_MODEL = os.getenv("EMBED_MODEL", "")

# обычный ответ — секунды; зависшие ответы провайдера (бывали по 60–270 с) обрываем и повторяем один раз
client = OpenAI(base_url=os.getenv("LLM_BASE_URL") or None, api_key=os.getenv("LLM_API_KEY") or "none", timeout=30, max_retries=1)

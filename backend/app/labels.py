"""Разметка обращения гостя дешёвой моделью: этап CJM, интент, тональность, служба. Любой сбой → безопасный дефолт."""
import json
import re

from .llm import MODEL_CHEAP, client
from .tools import DEPARTMENT_NAMES

STAGES = ["бронь", "заезд", "проживание", "выезд", "после выезда"]
INTENTS = ["вопрос", "заявка", "жалоба", "благодарность", "другое"]
DEFAULT = {"stage": "проживание", "intent": "другое", "sentiment": 0.0, "department": "Ресепшен"}
WEIGHT = {"жалоба": 0, "заявка": 1}  # чем меньше, тем «тяжелее» интент; остальные — 2

SYSTEM = f"""Ты размечаешь сообщения гостя отеля. Верни только JSON, без пояснений:
{{"stage": "...", "intent": "...", "sentiment": 0.0, "department": "..."}}
- stage — этап пути гостя: {" | ".join(STAGES)}. Гость сейчас живёт в отеле; если этап не ясен — «проживание».
- intent — {" | ".join(INTENTS)}. Просьба что-то сделать — «заявка», недовольство — «жалоба».
- sentiment — тональность от -1 (резкий негатив) через 0 (нейтрально) до 1 (восторг).
- department — служба, которой касается сообщение: {" | ".join(DEPARTMENT_NAMES)}. Справочные вопросы — «Ресепшен», жалоба на персонал — «Дежурный менеджер».
- Если в сообщении несколько тем, всё равно верни один объект — по самой серьёзной (жалоба важнее заявки, заявка важнее вопроса)."""


def parse(raw):
    """JSON из ответа модели → разметка. Неизвестное значение поля заменяется дефолтом.
    Массив (два интента в одном сообщении) → самый тяжёлый элемент: жалоба > заявка > прочее, тональность — минимальная."""
    m = re.search(r"\[.*\]|\{.*\}", raw or "", re.S)  # модели любят оборачивать JSON в ```json
    try:
        data = json.loads(m.group()) if m else {}
    except ValueError:
        data = {}
    items = [_one(d) for d in (data if isinstance(data, list) else [data]) if isinstance(d, dict)] or [dict(DEFAULT)]
    worst = min(items, key=lambda x: (WEIGHT.get(x["intent"], 2), x["sentiment"]))
    return worst | {"sentiment": min(x["sentiment"] for x in items)}


def _one(data):
    labels = dict(DEFAULT)
    for key, allowed in (("stage", STAGES), ("intent", INTENTS), ("department", DEPARTMENT_NAMES)):
        if data.get(key) in allowed:
            labels[key] = data[key]
    try:
        labels["sentiment"] = round(max(-1.0, min(1.0, float(data["sentiment"]))), 2)
    except (KeyError, TypeError, ValueError):
        pass
    return labels


def classify(text):
    try:
        raw = client.chat.completions.create(model=MODEL_CHEAP, temperature=0, messages=[
            {"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]).choices[0].message.content
        return parse(raw)
    except Exception as e:  # разметка не должна ронять чат
        print(f"[labels] разметка не удалась ({type(e).__name__}), беру дефолт")
        return dict(DEFAULT)

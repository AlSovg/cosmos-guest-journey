"""Учебный кейс для обучения персонала по проживанию с алертом или эскалацией. Гость обезличен: имя → «Гость»."""
import json
import re

from . import llm
from .llm import MODEL

SYSTEM = """Ты тренер по сервису в отеле. По хронологии обращений гостя и событий составь учебный кейс для обучения персонала.
Верни только JSON, без пояснений:
{"title": "короткое название", "situation": "что произошло, 2–4 предложения",
 "problem": "где ошибка или узкое место: какая служба, что пошло не так и почему",
 "scenario": ["шаг правильных действий персонала", "... 4–6 шагов"],
 "questions": ["вопрос для самопроверки", "... 3–4 вопроса"]}
Гостя называй только «Гость». Не выдумывай факты, которых нет в хронологии."""

PHONE = re.compile(r"\+?\d[\d\s()-]{8,}\d")
EMAIL = re.compile(r"\S+@\S+\.\w+")
LEAD_NUM = re.compile(r"^\s*(?:(?:шаг|вопрос)\s*)?\d+\s*[.):]\s*", re.I)


def parse(raw):
    """JSON из ответа модели → кейс; не хватает полей или меньше 3 вопросов → None."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        data = json.loads(m.group()) if m else {}
    except ValueError:
        return None
    # модель сама нумерует пункты («1. …», «Шаг 2:») — номер уже ставит <ol>, иначе «1. 1.»
    strs = lambda v: [t for s in v if isinstance(s, str) and (t := LEAD_NUM.sub("", s).strip())] if isinstance(v, list) else []  # noqa: E731
    case = {k: str(data.get(k) or "").strip() for k in ("title", "situation", "problem")}
    case |= {"scenario": strs(data.get("scenario")), "questions": strs(data.get("questions"))[:4]}
    if not all(case.values()) or len(case["questions"]) < 3:
        return None
    return case


def anonymize(text, name):
    for part in sorted({name, *name.replace(".", " ").split()}, key=len, reverse=True):
        if len(part) > 1:  # инициал «К.» не трогаем, иначе заменится буква в каждом слове
            text = re.sub(re.escape(part), "Гость", text)
    return EMAIL.sub("[email]", PHONE.sub("[телефон]", text))


def timeline(stay, messages, events, result):
    """Хронология без номера комнаты и ПДн: реплики, заявки, просрочки, эскалации, алерты, итоговый GJI."""
    lines = [f"Проживание: {stay['check_in']} — {stay['check_out']}. Итоговый индекс пути гостя (GJI): {result['score']} из 100."]
    for m in messages:
        who = "Гость" if m["role"] == "user" else "Консьерж"
        tag = f" [{m['stage']}, {m['intent']}, {m['department']}, тональность {m['sentiment']}]" if m["role"] == "user" else ""
        lines.append(f"{m['ts'][:16]} {who}{tag}: {m['text']}")
    for e in events:
        d = e["data"]
        text = {"request_created": lambda: f"заявка №{d['request_id']} → {d['department']}, SLA {d['sla_minutes']} мин",
                "request_closed": lambda: f"заявка №{d['request_id']} закрыта",
                "csat": lambda: f"оценка гостя по заявке №{d['request_id']}: {d['csat']} из 5",
                "sla_breach": lambda: f"нарушен SLA: {d['text']}",
                "escalation": lambda: f"эскалация дежурному менеджеру: {d['reason']}",
                "alert": lambda: f"алерт менеджеру: {d['reason']}"}.get(e["type"])
        if text:
            lines.append(f"{e['ts'][:16]} Событие: {text()}")
    lines[1:] = sorted(lines[1:], key=lambda s: s[:16])
    return anonymize("\n".join(lines), stay["guest_name"] or "")


def generate(stay, messages, events, result):
    prompt = timeline(stay, messages, events, result)
    for _ in range(2):  # один повтор, если модель вернула не тот формат
        raw = llm.client.with_options(timeout=90).chat.completions.create(model=MODEL, temperature=0.3, messages=[
            {"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]).choices[0].message.content
        case = parse(raw)
        if case:
            return case
    raise ValueError("модель не вернула кейс в нужном формате")

"""Агент-консьерж: найденные фрагменты базы знаний в системном промпте + цикл tool calling."""
import json
import re

from . import rag
from .llm import MODEL, client
from .tools import ACTIVE_STAY, FUNCS, TOOLS, _exec, now, run_tool

MAX_STEPS = 5
# ответ «сейчас создам заявку… подождите» без вызова инструмента — переспрашиваем с обязательным вызовом
PROMISE = re.compile(r"созда[мю]|оформлю|оформляю|оформил|передал|передам|передаю|отправлю|закажу|вызову|подождите", re.I)
# страховка эскалации: опасная ситуация в реплике гостя (основы слов) — escalate, даже если модель его не вызвала
DANGER = re.compile(r"протек|протеч|теч[её]т|луж[аеу]|затоп|\bдым|\bгар[ьи]|запах газа|газом|\bпожар\b|горит|загорел|травм|искрит|искры|током", re.I)
# разметка: жалоба с тональностью не выше этой — тоже escalate. Обычной поломке разметка даёт «жалоба» с тональностью
# от -0.6 до -0.8 («не работает кондиционер»), поэтому при пороге -0.5 и -0.8 правило эскалировало обычные просьбы.
# Явные жалобы получают -0.9
ANGRY = -0.9
# вызов, написанный текстом без имени («function {"type": "engineer", ...}»): имя по первому характерному аргументу
GUESS = {"reason": "escalate", "destination": "order_taxi", "persons": "book_restaurant", "details": "create_request",
         "type": "create_request", "request_id": "request_status", "time": "late_checkout"}

SYSTEM = """Ты — ИИ-консьерж отеля Cosmos Москва ВДНХ. Гость живёт в номере {room}. Сейчас {now}.

Правила:
- Отвечай по-русски, вежливо и коротко: 1–4 предложения.
- Факты об отеле (часы, цены, услуги, правила) бери только из раздела «База знаний» ниже. Ничего не придумывай. Если ответа там нет, честно скажи, что не знаешь, и предложи передать вопрос сотруднику; если гость согласен — вызови escalate.
- Просьбы гостя оформляй инструментами: уборка, принадлежности, прачечная, неисправность в номере, мини-бар, еда в номер → create_request; стол в ресторане → book_restaurant; поздний выезд → late_checkout; такси → order_taxi; вопрос о заявке → request_status.
- Неисправность в номере — это заявка инженеру (create_request, type=engineer). Если гость при этом недоволен или проблема повторяется, дополнительно вызови escalate.
- Жалоба, недовольство персоналом или сервисом, конфликт → сразу escalate.
- Опасная ситуация (пожар, дым, запах газа или гари, протечка, травма, угроза безопасности) → сразу escalate, даже если уже создал заявку инженеру, и посоветуй немедленно позвонить на ресепшен или по номеру 112.
- Если для заявки не хватает обязательной детали (время, число гостей), спроси один раз.
- После вызова инструмента назови гостю номер заявки и ожидаемое время. Не показывай JSON и внутренние поля.

База знаний (фрагменты, ближайшие к вопросу гостя):
{kb}"""


def text_call(content):
    """Вызов инструмента, который модель вывела текстом в ответе, → (name, arguments JSON) или None."""
    m = re.search(r"(\w+)?\s*(\{.*\})", content or "", re.S)
    try:
        args = json.loads(m.group(2)) if m else None
    except ValueError:
        return None
    if not isinstance(args, dict):
        return None
    if args.get("name") in FUNCS:  # {"name": ..., "arguments": {...}}
        name, args = args["name"], args.get("arguments") or args.get("parameters") or {}
        args = json.loads(args) if isinstance(args, str) else args
    else:
        name = m.group(1) if m.group(1) in FUNCS else next((n for k, n in GUESS.items() if k in args), None)
    return (name, json.dumps(args, ensure_ascii=False)) if name else None


def restore(messages):
    """Строки таблицы messages (tool_calls уже списком) → история диалога в формате OpenAI вместе с вызовами инструментов."""
    history = []
    for m in messages:
        ids = [f"m{m['id']}_{i}" for i in range(len(m.get("tool_calls") or []))]
        if ids:
            history.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": i, "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                for i, c in zip(ids, m["tool_calls"])]})
            history += [{"role": "tool", "tool_call_id": i, "content": json.dumps(c["result"], ensure_ascii=False)}
                        for i, c in zip(ids, m["tool_calls"])]
        history.append({"role": m["role"], "content": m["text"]})
    return history


class Concierge:
    def __init__(self, room, on_tool=None, history=None):
        self.room, self.on_tool, self.history = str(room), on_tool, history or []

    def ask(self, text, labels=None):
        """Ответ гостю. labels — разметка реплики (app/labels.py), нужна страховке эскалации."""
        self.done, self.auto = [], None  # вызовы инструментов в этом ответе; причина автоэскалации
        reply = self._loop(text)
        reason = self._must_escalate(text, labels)
        if reason:
            result = self._call("escalate", json.dumps({"reason": f"Автоэскалация: {reason}"}, ensure_ascii=False))
            if "request_id" in result:
                self.auto = reason
                reply = f"{reply} Я также передал обращение дежурному менеджеру, заявка №{result['request_id']}.".strip()
                if self.history[-1]["role"] == "assistant":
                    self.history[-1]["content"] = reply
        return reply

    def _must_escalate(self, text, labels):
        """Причина эскалации, которую модель пропустила, или None."""
        if any(name == "escalate" for name, _ in self.done):
            return None
        _, open_ = _exec(f"SELECT id FROM requests WHERE type = 'escalation' AND status IN ('new', 'in_progress') AND stay_id = ({ACTIVE_STAY})",
                         (self.room, now().date().isoformat()))
        if open_:  # менеджер уже занимается проживанием — не дублируем
            return None
        if m := DANGER.search(text):
            return f"опасная ситуация («{m.group()}»)"
        if labels and labels.get("intent") == "жалоба" and labels.get("sentiment", 0) <= ANGRY:
            return f"жалоба, тональность {labels['sentiment']}"
        for name, result in self.done:  # повторная неисправность за проживание (повтор полотенец — не повод)
            if name == "create_request" and result.get("department") == "Инженерная служба":
                rid = result["request_id"]
                _, prev = _exec("SELECT id FROM requests WHERE type = 'engineer' AND id < ? AND stay_id = (SELECT stay_id FROM requests WHERE id = ?)",
                                (rid, rid))
                if prev:
                    return f"повторная неисправность (прошлая заявка №{prev[-1]['id']})"
        return None

    def _call(self, name, args):
        result = run_tool(self.room, name, args)
        self.done.append((name, result))
        if self.on_tool:
            self.on_tool(name, args, result)
        return result

    def _loop(self, text):
        self.history.append({"role": "user", "content": text})
        # ponytail: поиск только по последней реплике; если уточнения («а в выходные?») будут промахиваться — переписывать запрос дешёвой моделью
        kb = "\n\n".join(f"[{c['source']}]\n{c['text']}" for c in rag.search(text))
        system = {"role": "system", "content": SYSTEM.format(room=self.room, now=now().strftime("%d.%m.%Y %H:%M"), kb=kb)}
        extra = {}
        for step in range(MAX_STEPS):
            msg = client.chat.completions.create(model=MODEL, messages=[system, *self.history], tools=TOOLS, **extra).choices[0].message
            extra, content = {}, msg.content
            calls = [(c.id, c.function.name, c.function.arguments) for c in msg.tool_calls or []]
            if not calls and (found := text_call(content)):
                calls, content = [(f"text_{step}", *found)], None
            if not calls:
                if step == 0 and PROMISE.search(content or ""):
                    extra = {"tool_choice": "required"}
                    continue
                self.history.append({"role": "assistant", "content": content or ""})
                return (content or "").strip()
            self.history.append({"role": "assistant", "content": content, "tool_calls": [
                {"id": i, "type": "function", "function": {"name": name, "arguments": args}} for i, name, args in calls]})
            for i, name, args in calls:
                result = self._call(name, args)
                self.history.append({"role": "tool", "tool_call_id": i, "content": json.dumps(result, ensure_ascii=False)})
        return "Извините, не удалось обработать запрос. Пожалуйста, обратитесь на ресепшен."

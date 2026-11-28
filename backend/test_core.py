"""Самопроверка без LLM: python test_core.py (или pytest). RAG через fastembed, заявки во временной SQLite."""
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS

os.environ["EMBED_MODEL"] = ""  # локальные эмбеддинги, ключ не нужен

from app import agent, rag, tools  # noqa: E402

TMP = Path(tempfile.mkdtemp())
rag.CACHE = TMP / "index.npz"
tools.DB_PATH = TMP / "test.db"

RAG_CASES = {
    "Во сколько завтрак?": "food.md#Завтрак",
    "Можно жить в номере с собакой?": "rules.md#Проживание с животными",
    "Сколько стоит парковка машины?": "services.md#Парковка",
    "До скольки работает бассейн?": "infrastructure.md#Фитнес-клуб и бассейн",
    "Как подключиться к вайфаю?": "infrastructure.md#Wi-Fi",
    "Можно выехать позже, в 14 часов?": "rules.md#Поздний выезд",
}


def test_rag():
    for q, expected in RAG_CASES.items():
        top = [c["source"] for c in rag.search(q, k=3)]
        print(f"  {q!r} -> {top}")
        assert expected in top, f"{q!r}: ждали {expected}, получили {top}"


def test_tools():
    r = tools.create_request("412", "cleaning", "Уборка после 15:00")
    assert r["department"] == "Хозяйственная служба" and r["sla_minutes"] == 30
    assert tools.create_request("412", "engineer", "Не работает кондиционер", "high")["sla_minutes"] == 15
    assert tools.create_request("412", "unknown", "что-то")["department"] == "Ресепшен"

    one = tools.request_status("412", r["request_id"])["requests"][0]
    assert one["type"] == "cleaning" and one["status"] == "new"
    assert len(tools.request_status("412")["requests"]) == 3
    assert "error" in tools.request_status("999", r["request_id"])  # чужая заявка не видна

    assert tools.late_checkout("412", "14:00")["tariff"] == "бесплатно"
    assert tools.late_checkout("412", "17")["tariff"] == "50% стоимости номера"
    assert "error" in tools.late_checkout("412", "11:00")
    assert "error" in tools.book_restaurant("412", "09:00", 2)
    assert tools.book_restaurant("412", "19:30", 2)["department"] == "Ресторан «Совет №7»"
    assert tools.escalate("412", "Грубость на ресепшене")["sla_minutes"] == 5
    assert "error" in tools.run_tool("412", "late_checkout", '{"time": "abc"}')
    _, rows = tools._exec("SELECT COUNT(*) AS n FROM requests")
    assert rows[0]["n"] == 7


def test_agent_loop():
    """Цикл tool calling на подставном клиенте: модель вызывает инструмент, потом отвечает."""
    call = NS(id="c1", function=NS(name="create_request", arguments=json.dumps({"type": "amenities", "details": "Фен"})))
    replies = iter([NS(content=None, tool_calls=[call]), NS(content="Заявка принята", tool_calls=None)])
    seen = []
    fake = NS(chat=NS(completions=NS(create=lambda **kw: seen.append(kw) or NS(choices=[NS(message=next(replies))]))))
    real, agent.client = agent.client, fake
    try:
        bot = agent.Concierge("501")
        assert bot.ask("Принесите фен") == "Заявка принята"
    finally:
        agent.client = real
    assert "База знаний" in seen[0]["messages"][0]["content"]
    assert [m["role"] for m in bot.history] == ["user", "assistant", "tool", "assistant"]
    assert tools.request_status("501")["requests"][0]["details"] == "Фен"


def run_fake(replies, text, room="601", labels=None):
    """Concierge на подставном клиенте с очередью ответов → (ответ, [(инструмент, результат)], аргументы запросов к модели)."""
    replies, seen, calls = iter(replies), [], []
    fake = NS(chat=NS(completions=NS(create=lambda **kw: seen.append(kw) or NS(choices=[NS(message=next(replies))]))))
    real, agent.client = agent.client, fake
    try:
        reply = agent.Concierge(room, on_tool=lambda name, args, result: calls.append((name, result))).ask(text, labels)
    finally:
        agent.client = real
    return reply, calls, seen


def test_text_call_and_promise():
    """Слабые модели: вызов текстом в ответе и обещание без вызова — оба превращаются в заявку."""
    found = agent.text_call('Я создам заявку.\n\nfunction {"details":"Кондиционер","type":"engineer","urgency":"high"}')
    assert found[0] == "create_request" and json.loads(found[1])["type"] == "engineer"
    assert agent.text_call('{"name": "escalate", "arguments": {"reason": "Грубость"}}')[0] == "escalate"
    assert agent.text_call('order_taxi {"destination": "Шереметьево"}')[0] == "order_taxi"
    assert agent.text_call("Завтрак с 6:45 до 10:30.") is None

    done = NS(content="Заявка №1 принята", tool_calls=None)
    reply, calls, _ = run_fake([NS(content='function {"details":"Фен","type":"amenities"}', tool_calls=None), done], "Принесите фен")
    assert reply == "Заявка №1 принята" and calls[0][0] == "create_request" and calls[0][1]["department"] == "Хозяйственная служба"

    call = NS(id="c1", function=NS(name="create_request", arguments='{"type": "cleaning", "details": "Уборка"}'))
    reply, calls, seen = run_fake([NS(content="Сейчас создам заявку, подождите.", tool_calls=None),
                                   NS(content=None, tool_calls=[call]), done], "Пришлите уборку")
    assert [c[0] for c in calls] == ["create_request"] and seen[1]["tool_choice"] == "required" and "tool_choice" not in seen[2]
    # обычный ответ на вопрос не переспрашивается
    reply, calls, seen = run_fake([NS(content="Завтрак с 6:45 до 10:30.", tool_calls=None)], "Во сколько завтрак?")
    assert len(seen) == 1 and not calls


def test_auto_escalate():
    """Страховка: опасная ситуация, злая жалоба, повторная неисправность → escalate, даже если модель его не вызвала."""
    ok = NS(content="Принято.", tool_calls=None)
    reply, calls, _ = run_fake([ok], "Из-под раковины течёт вода, лужа на полу")
    assert [c[0] for c in calls] == ["escalate"] and "дежурному менеджеру" in reply
    esc = NS(content=None, tool_calls=[NS(id="c1", function=NS(name="escalate", arguments='{"reason": "Пахнет гарью"}'))])
    _, calls, _ = run_fake([esc, ok], "В коридоре пахнет гарью")
    assert [c[0] for c in calls] == ["escalate"]  # модель сама вызвала — второй раз не дублируем
    _, calls, _ = run_fake([ok], "Это безобразие", labels={"intent": "жалоба", "sentiment": -0.9})
    assert [c[0] for c in calls] == ["escalate"]
    _, calls, _ = run_fake([ok], "Шумновато", labels={"intent": "жалоба", "sentiment": -0.7})
    assert not calls

    today = tools.now().date()
    tools._exec("INSERT INTO stays (room, guest_name, check_in, check_out) VALUES ('701', 'Гость', ?, ?)",
                (today.isoformat(), (today + timedelta(days=1)).isoformat()))
    req = lambda kind: NS(content=None, tool_calls=[NS(id="c1", function=NS(name="create_request", arguments=json.dumps({"type": kind, "details": "x"})))])  # noqa: E731
    for kind in ("amenities", "amenities", "engineer"):  # обычные просьбы, повтор полотенец — без эскалации
        _, calls, _ = run_fake([req(kind), ok], "Просьба", room="701")
        assert [c[0] for c in calls] == ["create_request"]
    reply, calls, _ = run_fake([req("engineer"), ok], "Опять не работает", room="701")
    assert [c[0] for c in calls] == ["create_request", "escalate"] and calls[1][1]["department"] == "Дежурный менеджер"
    _, calls, _ = run_fake([req("engineer"), ok], "И снова не работает", room="701")
    assert [c[0] for c in calls] == ["create_request"]  # эскалация по проживанию уже открыта — не дублируем


if __name__ == "__main__":
    for t in (test_rag, test_tools, test_agent_loop, test_text_call_and_promise, test_auto_escalate):
        t()
        print(f"OK {t.__name__}")

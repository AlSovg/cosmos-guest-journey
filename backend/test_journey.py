"""Этап 2 без ключа API: python test_journey.py (или pytest). GJI на сценариях, разметка, API через TestClient на подставных LLM."""
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

os.environ["EMBED_MODEL"] = ""  # как в test_core: локальные эмбеддинги, ключ не нужен

from fastapi.testclient import TestClient  # noqa: E402

from app import agent, api, cases, gji, labels, rag, simulate, tools  # noqa: E402

T0 = datetime(2026, 11, 1, 10, 0)


def ev(type, minutes, **data):
    return {"type": type, "ts": (T0 + timedelta(minutes=minutes)).isoformat(timespec="milliseconds"), "data": data}


def msg(minutes, text, sentiment=0.0, intent="вопрос", department="Ресепшен"):
    return ev("message", minutes, text=text, stage="проживание", intent=intent, sentiment=sentiment, department=department)


def kinds(result):
    return [f["kind"] for f in result["factors"]]


def test_gji_calm():
    r = gji.compute([msg(0, "Во сколько завтрак?"), msg(5, "Спасибо!", 0.8, "благодарность")], T0 + timedelta(hours=1))
    assert r["score"] == 80 and kinds(r) == ["base"]
    assert gji.alert_reason(r) is None


def test_gji_negative_sla_alert():
    events = [msg(0, "Не работает кондиционер, жарко!", -0.6, "заявка", "Инженерная служба"),
              ev("request_created", 0, request_id=1, tool="create_request", department="Инженерная служба", sla_minutes=15)]
    # через 10 минут SLA ещё не нарушен
    r = gji.compute(events, T0 + timedelta(minutes=10))
    assert r["score"] == 80 - 12 and gji.alert_reason(r) is None
    # через 40 минут заявка открыта дольше SLA → 80 − 12 − 15 = 53, повторная жалоба → ещё −16 и −10
    events.append(msg(35, "Кондиционер так и не починили, безобразие", -0.8, "жалоба", "Инженерная служба"))
    r = gji.compute(events, T0 + timedelta(minutes=40))
    assert kinds(r) == ["base", "negative", "sla_breach", "negative", "repeat"], kinds(r)
    assert r["score"] == 80 - 12 - 15 - 16 - 10 == 27
    assert gji.alert_reason(r) == "Негатив (-0.8): «Кондиционер так и не починили, безобразие»"
    # после алерта в 10:41 новых негативных факторов нет — повторного алерта нет
    assert gji.alert_reason(r, (T0 + timedelta(minutes=41)).isoformat()) is None


def test_gji_fast_close_csat():
    events = [msg(0, "Принесите, пожалуйста, полотенца", 0.0, "заявка", "Хозяйственная служба"),
              ev("request_created", 0, request_id=7, tool="create_request", department="Хозяйственная служба", sla_minutes=15),
              ev("request_closed", 10, request_id=7, department="Хозяйственная служба"),
              ev("csat", 11, request_id=7, csat=5)]
    r = gji.compute(events, T0 + timedelta(hours=2))
    assert r["score"] == 80 + 5 + 6 == 91 and kinds(r) == ["base", "on_time", "csat"]
    # закрыта позже SLA — бонуса нет, штраф
    events[2] = ev("request_closed", 30, request_id=7, department="Хозяйственная служба")
    assert gji.compute(events, T0 + timedelta(hours=2))["score"] == 80 - 15 + 6


def test_gji_escalation_and_clamp():
    r = gji.compute([ev("escalation", 0, request_id=3, reason="Грубость на ресепшене")], T0)
    assert r["score"] == 65 and gji.alert_reason(r) == "Эскалация менеджеру: Грубость на ресепшене"  # алерт при индексе выше 50
    angry = [msg(i, "Ужасно", -1.0, "жалоба", "Ресепшен") for i in range(6)]
    assert gji.compute(angry, T0)["score"] == 0


def test_labels_parse():
    ok = labels.parse('```json\n{"stage": "выезд", "intent": "заявка", "sentiment": -3, "department": "Ресепшен"}\n```')
    assert ok == {"stage": "выезд", "intent": "заявка", "sentiment": -1.0, "department": "Ресепшен"}
    assert labels.parse('{"stage": "космос", "sentiment": "плохо"}') == labels.DEFAULT
    assert labels.parse("не JSON") == labels.DEFAULT
    # два интента в одном сообщении — модель вернула массив: берём самый тяжёлый элемент и минимальную тональность
    two = labels.parse('[{"stage": "проживание", "intent": "вопрос", "sentiment": -0.6, "department": "Ресепшен"},'
                       ' {"stage": "проживание", "intent": "заявка", "sentiment": -0.4, "department": "Инженерная служба"}]')
    assert two == {"stage": "проживание", "intent": "заявка", "sentiment": -0.6, "department": "Инженерная служба"}


# --- API на подставных моделях ---

def fake_label(text):
    if "опять" in text:
        return {"stage": "проживание", "intent": "жалоба", "sentiment": -0.9, "department": "Инженерная служба"}
    if "долго" in text:
        return {"stage": "проживание", "intent": "жалоба", "sentiment": -0.5, "department": "Ресепшен"}
    if "кондиционер" in text:
        return {"stage": "проживание", "intent": "заявка", "sentiment": -0.3, "department": "Инженерная служба"}
    return {"stage": "проживание", "intent": "вопрос", "sentiment": 0.0, "department": "Ресепшен"}


CONCIERGE_CALLS = []  # messages каждого запроса консьержа: история диалога должна приходить из БД


def fake_create(model, messages, **kw):
    """Классификатор (без tools) отвечает JSON; консьерж вызывает инструмент по ключевому слову, после результата — текст."""
    last = messages[-1]
    if "tools" in kw:
        CONCIERGE_CALLS.append(messages)
    if "tools" not in kw:
        return NS(choices=[NS(message=NS(content=json.dumps(fake_label(last["content"]), ensure_ascii=False)))])
    call = None
    if last["role"] == "user" and "опять" in last["content"]:
        call = ("escalate", {"reason": "Кондиционер сломан повторно"})
    elif last["role"] == "user" and "кондиционер" in last["content"]:
        call = ("create_request", {"type": "engineer", "details": "Не работает кондиционер", "urgency": "high"})
    if call:
        tc = NS(id="c1", function=NS(name=call[0], arguments=json.dumps(call[1], ensure_ascii=False)))
        return NS(choices=[NS(message=NS(content=None, tool_calls=[tc]))])
    return NS(choices=[NS(message=NS(content=" Готово.", tool_calls=None))])


FAKE = NS(chat=NS(completions=NS(create=fake_create)))
_saved = None


def setup_module(_=None):
    global _saved
    _saved = tools.DB_PATH, agent.client, labels.client, rag.search
    tools.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
    agent.client = labels.client = FAKE
    rag.search = lambda query, k=4: []  # RAG проверяет test_core


def teardown_module(_=None):
    tools.DB_PATH, agent.client, labels.client, rag.search = _saved


def test_api():
    c = TestClient(api.app)
    old = tools.create_request("412", "cleaning", "Заявка прошлого гостя")["request_id"]  # до заезда: без проживания
    assert c.get("/api/chat", params={"room": "412"}).json() == {"stay_id": None, "messages": []}
    r = c.post("/api/chat", json={"room": "412", "message": "Во сколько завтрак?"}).json()
    assert r["reply"] == "Готово." and r["tool_calls"] == [] and r["gji"] == 80
    assert r["labels"]["intent"] == "вопрос"
    stay_id = r["stay_id"]

    r = c.post("/api/chat", json={"room": "412", "message": "Не работает кондиционер"}).json()
    assert r["stay_id"] == stay_id and r["tool_calls"][0]["name"] == "create_request" and r["gji"] == 74
    request_id = r["tool_calls"][0]["result"]["request_id"]
    assert c.get("/api/alerts").json() == []
    # request_status видит только заявки текущего проживания: заявка прошлого гостя этого номера скрыта
    assert [q["id"] for q in tools.request_status("412")["requests"]] == [request_id]
    assert "error" in tools.request_status("412", old)

    # гостевая история: без разметки, у ответа консьержа — вызовы инструментов (карточки в виджете после перезагрузки)
    hist = c.get("/api/chat", params={"room": "412"}).json()
    assert hist["stay_id"] == stay_id and [m["role"] for m in hist["messages"]] == ["user", "assistant"] * 2
    assert "intent" not in hist["messages"][0] and hist["messages"][1]["tool_calls"] == []
    assert hist["messages"][3]["tool_calls"][0]["name"] == "create_request"
    assert hist["messages"][3]["tool_calls"][0]["result"]["request_id"] == request_id

    r = c.post("/api/chat", json={"room": "412", "message": "Кондиционер опять не работает!"}).json()
    assert r["tool_calls"][0]["name"] == "escalate"
    # история пришла из БД (кэша в памяти нет): прошлый вызов инструмента и его результат на месте
    sent = next(m for m in CONCIERGE_CALLS if m[-1].get("content") == "Кондиционер опять не работает!")
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user", "assistant", "tool", "assistant", "user"]
    assert r["gji"] == 74 - 18 - 10 - 15 == 31
    alerts = c.get("/api/alerts").json()
    assert len(alerts) == 1 and alerts[0]["room"] == "412" and not alerts[0]["ack"]

    assert c.post("/api/chat", json={"room": "412", "message": "Почему так долго?"}).json()["gji"] == 21
    assert len(c.get("/api/alerts").json()) == 1  # пока не подтверждён — без дубликатов

    stays = c.get("/api/stays").json()
    assert [s["id"] for s in stays] == [stay_id] and stays[0]["open_alerts"] == 1
    detail = c.get(f"/api/stays/{stay_id}").json()
    assert detail["factors"][0] == {"kind": "base", "delta": 80, "text": "Стартовое значение", "ts": ""}
    assert {"message", "request_created", "escalation", "alert"} <= {e["type"] for e in detail["events"]}
    assert len(detail["messages"]) == 8 and all(rq["stay_id"] == stay_id for rq in detail["requests"])

    escalation_id = next(rq["id"] for rq in detail["requests"] if rq["type"] == "escalation")
    assert c.post(f"/api/requests/{escalation_id}/start").json()["status"] == "in_progress"
    assert c.post(f"/api/requests/{escalation_id}/start").status_code == 409
    assert c.post("/api/requests/999/start").status_code == 404

    assert c.post(f"/api/alerts/{alerts[0]['id']}/ack").json()["ack"] is True
    before = c.get(f"/api/stays/{stay_id}").json()["gji"]
    closed = c.post(f"/api/requests/{request_id}/close", json={"csat": 5}).json()
    assert closed["status"] == "done" and closed["gji"] == before + 5 + 6
    assert c.post(f"/api/requests/{request_id}/close").status_code == 409
    assert c.post(f"/api/requests/{request_id}/close", json={"csat": 9}).status_code == 422
    assert c.post("/api/requests/999/close").status_code == 404
    assert len(c.get("/api/alerts").json()) == 1  # после подтверждения новых негативных факторов не было

    rows = c.get("/api/requests").json()
    assert {rq["type"] for rq in rows} == {"cleaning", "engineer", "escalation"} and not any(rq["overdue"] for rq in rows)
    cells = c.get("/api/analytics/heatmap").json()["cells"]
    eng = next(x for x in cells if x["department"] == "Инженерная служба")
    assert eng["count"] == 2 and eng["negative_share"] == 1.0
    sla = {x["department"]: x for x in c.get("/api/analytics/sla").json()}
    assert sla["Инженерная служба"]["closed"] == 1 and sla["Инженерная служба"]["avg_csat"] == 5

    assert c.post("/api/chat", json={"room": "", "message": "x"}).status_code == 422

    # сдвиг часов для проверки SLA: через час открытая эскалация (SLA 5 мин) просрочена, в GJI — штраф
    os.environ["TIME_SHIFT_MINUTES"] = "60"
    try:
        assert next(rq for rq in c.get("/api/requests").json() if rq["id"] == escalation_id)["overdue"]
        assert "sla_breach" in kinds(c.get(f"/api/stays/{stay_id}").json())
    finally:
        del os.environ["TIME_SHIFT_MINUTES"]


def test_api_labels_fallback():
    """Классификатор падает — чат всё равно отвечает, разметка дефолтная."""
    def broken(**kw):
        if "tools" not in kw:
            raise RuntimeError("LLM упала")
        return fake_create(**kw)
    labels.client = NS(chat=NS(completions=NS(create=broken)))
    try:
        r = TestClient(api.app).post("/api/chat", json={"room": "501", "message": "Привет"}).json()
    finally:
        labels.client = FAKE
    assert r["reply"] == "Готово." and r["labels"] == labels.DEFAULT


CASE = {"title": "Кондиционер вечером", "situation": "Гость Анна К. дважды писал.", "problem": "Инженерная служба опоздала.",
        "scenario": ["Извиниться", "Проверить заявку", "Позвонить гостю", "Компенсировать"],
        "questions": ["Кто отвечает?", "Какой SLA?", "Когда эскалировать?", "Что сказать гостю?", "Лишний вопрос?"]}


def test_case_parse_and_anonymize():
    case = cases.parse("```json\n" + json.dumps(CASE, ensure_ascii=False) + "\n```")
    assert case["questions"] == CASE["questions"][:4] and case["scenario"] == CASE["scenario"]
    assert cases.parse(json.dumps(CASE | {"questions": ["Один?", "Два?"]})) is None
    assert cases.parse(json.dumps(CASE | {"problem": ""})) is None and cases.parse("не JSON") is None
    numbered = cases.parse(json.dumps(CASE | {"scenario": ["1. Извиниться", "2) Вызвать инженера", "Шаг 3: Проверить"]}, ensure_ascii=False))
    assert numbered["scenario"] == ["Извиниться", "Вызвать инженера", "Проверить"]
    text = cases.anonymize("Анна К. оставила +7 (999) 123-45-67 и anna@mail.ru, Анна ждёт", "Анна К.")
    assert text == "Гость оставила [телефон] и [email], Гость ждёт"


def test_case_endpoint():
    """Кейс: 409 без алерта и эскалации; при эскалации — генерация один раз, имя гостя в промпт не уходит."""
    c = TestClient(api.app)
    prompts = []

    def create(model, messages, **kw):
        prompts.append(messages[1]["content"])
        return NS(choices=[NS(message=NS(content=json.dumps(CASE, ensure_ascii=False)))])
    saved, cases.llm.client = cases.llm.client, NS(with_options=lambda **kw: NS(chat=NS(completions=NS(create=create))))
    try:
        calm = c.post("/api/chat", json={"room": "702", "message": "Во сколько завтрак?"}).json()["stay_id"]
        assert c.post(f"/api/stays/{calm}/case").status_code == 409
        stay_id = tools._exec("INSERT INTO stays (room, guest_name, check_in, check_out) VALUES ('703', 'Ирина П.', ?, ?)",
                              (tools.now().date().isoformat(), (tools.now().date() + timedelta(days=2)).isoformat()))[0]
        api.save_guest_message(stay_id, "Ирина П., номер грязный!", {"stage": "заезд", "intent": "жалоба", "sentiment": -0.8,
                                                                    "department": "Хозяйственная служба"})
        api.log_tool(stay_id, "escalate", '{"reason": "грязный номер"}', tools.escalate("703", "грязный номер"))
        assert not c.get(f"/api/stays/{stay_id}").json()["has_case"]
        first = c.post(f"/api/stays/{stay_id}/case").json()
        again = c.post(f"/api/stays/{stay_id}/case").json()
    finally:
        cases.llm.client = saved
    assert len(prompts) == 1 and first == again and first["title"] == CASE["title"]
    assert "Ирина" not in prompts[0] and "703" not in prompts[0] and "эскалация" in prompts[0]
    assert c.get(f"/api/stays/{stay_id}").json()["has_case"]


def test_simulate():
    """Симулятор: число путей, большинство GJI ≥ 70, узкое место — инженерная служба, детерминированность по seed."""
    anchor = datetime(2026, 11, 1, 21, 0)
    a = simulate.simulate(30, days=14, seed=7, anchor=anchor)
    assert a["stays"] == 30 and a["messages"] > 60 and a["requests"] > 30
    assert a["good_share"] >= 0.6 and 0 < a["alert_share"] < 0.5
    assert tools._exec("SELECT COUNT(*) AS n FROM stays WHERE synthetic = 0")[1][0]["n"] == 0
    cells = api.heatmap()["cells"]
    assert {x["stage"] for x in cells} <= set(labels.STAGES) and {x["department"] for x in cells} <= set(tools.DEPARTMENT_NAMES)
    assert simulate.simulate(30, days=14, seed=7, anchor=anchor) == a
    assert simulate.simulate(30, days=14, seed=8, anchor=anchor)["scores"] != a["scores"]
    assert "TIME_SHIFT_MINUTES" not in os.environ


if __name__ == "__main__":
    setup_module()
    try:
        for t in (test_gji_calm, test_gji_negative_sla_alert, test_gji_fast_close_csat, test_gji_escalation_and_clamp,
                  test_labels_parse, test_api, test_api_labels_fallback, test_case_parse_and_anonymize, test_case_endpoint,
                  test_simulate):
            t()
            print(f"OK {t.__name__}")
    finally:
        teardown_module()

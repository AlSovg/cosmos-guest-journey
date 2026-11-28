"""HTTP API консьержа и дашборда менеджера: python -m app.api (порт API_PORT из .env, по умолчанию 8000)."""
import json
import os
from datetime import datetime, timedelta

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from . import cases, gji
from .agent import Concierge, restore
from .labels import STAGES, classify
from .tools import ACTIVE_STAY, DEPARTMENT_NAMES, _exec, now

app = FastAPI(title="Космос.Путь гостя")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],  # Nuxt dev
                   allow_methods=["*"], allow_headers=["*"])

HISTORY = 20  # сколько последних сообщений проживания консьерж видит как контекст диалога


def _now():
    return now().isoformat(timespec="milliseconds")


def log(stay_id, type, data, ts=None):
    _exec("INSERT INTO events (stay_id, type, ts, data) VALUES (?, ?, ?, ?)",
          (stay_id, type, ts or _now(), json.dumps(data, ensure_ascii=False)))


def events(stay_id):
    _, rows = _exec("SELECT id, type, ts, data FROM events WHERE stay_id = ? ORDER BY ts, id", (stay_id,))
    return [r | {"data": json.loads(r["data"])} for r in rows]


def refresh(stay_id):
    """Пересчитать GJI, записать в журнал найденные просрочки SLA, при необходимости создать алерт."""
    evs = events(stay_id)
    result = gji.compute(evs, now())
    logged = {e["data"]["request_id"] for e in evs if e["type"] == "sla_breach"}
    for f in result["factors"]:
        if f["kind"] == "sla_breach" and f["request_id"] not in logged:
            log(stay_id, "sla_breach", {"request_id": f["request_id"], "text": f["text"]}, f["ts"])
    _, last = _exec("SELECT ack, acked_at FROM alerts WHERE stay_id = ? ORDER BY id DESC LIMIT 1", (stay_id,))
    if not last or last[0]["ack"]:  # пока прошлый алерт не подтверждён, новый не создаём
        reason = gji.alert_reason(result, last[0]["acked_at"] if last else "")
        if reason:
            alert_id, _ = _exec("INSERT INTO alerts (stay_id, reason, gji, created_at) VALUES (?, ?, ?, ?)",
                                (stay_id, reason, result["score"], _now()))
            log(stay_id, "alert", {"alert_id": alert_id, "reason": reason, "gji": result["score"]})
    return result


def _messages(stay_id, sql="SELECT * FROM messages WHERE stay_id = ? ORDER BY ts, id", args=()):
    _, rows = _exec(sql, (stay_id, *args))
    return [r | {"tool_calls": json.loads(r["tool_calls"] or "[]")} for r in rows]


def _stay(stay_id):
    _, rows = _exec("SELECT * FROM stays WHERE id = ?", (stay_id,))
    if not rows:
        raise HTTPException(404, "Проживание не найдено")
    return rows[0]


class ChatIn(BaseModel):
    room: str = Field(min_length=1, max_length=10)
    message: str = Field(min_length=1, max_length=2000)


@app.get("/api/chat")
def chat_history(room: str):
    """История чата для виджета гостя: только текущее проживание, без разметки."""
    _, rows = _exec(ACTIVE_STAY, (room, now().date().isoformat()))
    if not rows:
        return {"stay_id": None, "messages": []}
    return {"stay_id": rows[0]["id"], "messages": [{k: m[k] for k in ("id", "role", "text", "ts", "tool_calls")}
                                                   for m in _messages(rows[0]["id"])]}


@app.post("/api/chat")
def chat(body: ChatIn):
    today = now().date()
    _, rows = _exec(ACTIVE_STAY, (body.room, today.isoformat()))
    # ponytail: проживание создаётся по первому сообщению на 2 дня; в пилоте берётся из PMS
    stay_id = rows[0]["id"] if rows else _exec(
        "INSERT INTO stays (room, guest_name, check_in, check_out) VALUES (?, ?, ?, ?)",
        (body.room, f"Гость {body.room}", today.isoformat(), (today + timedelta(days=2)).isoformat()))[0]

    # история диалога — из БД, поэтому рестарт сервера контекст не теряет
    history = restore(_messages(stay_id, "SELECT * FROM (SELECT * FROM messages WHERE stay_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id",
                                (HISTORY,)))
    labels = classify(body.message)
    save_guest_message(stay_id, body.message, labels)
    tool_calls = []
    try:
        reply = Concierge(body.room, lambda *call: tool_calls.append(log_tool(stay_id, *call)), history).ask(body.message, labels)
    except Exception as e:  # ключ, модель, сеть
        raise HTTPException(502, f"LLM недоступна: {type(e).__name__}")
    save_reply(stay_id, reply, tool_calls)
    return {"stay_id": stay_id, "reply": reply, "tool_calls": tool_calls, "labels": labels,
            "gji": refresh(stay_id)["score"]}


# Запись реплик и вызовов инструментов — общая для чата и симулятора (app/simulate.py)
def save_guest_message(stay_id, text, labels):
    message_id, _ = _exec(
        "INSERT INTO messages (stay_id, role, text, ts, stage, intent, sentiment, department) VALUES (?, 'user', ?, ?, ?, ?, ?, ?)",
        (stay_id, text, _now(), labels["stage"], labels["intent"], labels["sentiment"], labels["department"]))
    _exec("UPDATE stays SET stage = ? WHERE id = ?", (labels["stage"], stay_id))
    log(stay_id, "message", {"message_id": message_id, "text": text, **labels})


def log_tool(stay_id, name, arguments, result):
    """Вызов инструмента → запись в журнал (заявка, эскалация) и карточка {name, arguments, result} для ответа."""
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        args = arguments
    if "request_id" in result:
        log(stay_id, "request_created", {"request_id": result["request_id"], "tool": name,
                                         "department": result["department"], "sla_minutes": result["sla_minutes"]})
        if name == "escalate":
            log(stay_id, "escalation", {"request_id": result["request_id"], "reason": args.get("reason", "")})
    return {"name": name, "arguments": args, "result": result}


def save_reply(stay_id, reply, tool_calls):
    _exec("INSERT INTO messages (stay_id, role, text, ts, tool_calls) VALUES (?, 'assistant', ?, ?, ?)",
          (stay_id, reply, _now(), json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None))


@app.get("/api/stays")
def stays():
    _, rows = _exec("SELECT * FROM stays WHERE check_out >= ? ORDER BY id DESC", (now().date().isoformat(),))
    for r in rows:
        r["gji"] = refresh(r["id"])["score"]
        r["open_alerts"] = _exec("SELECT COUNT(*) AS n FROM alerts WHERE stay_id = ? AND ack = 0", (r["id"],))[1][0]["n"]
    return rows


@app.get("/api/stays/{stay_id}")
def stay(stay_id: int):
    s = _stay(stay_id)
    result = refresh(stay_id)
    q = lambda table, order: _exec(f"SELECT * FROM {table} WHERE stay_id = ? ORDER BY {order}", (stay_id,))[1]  # noqa: E731
    return s | {"gji": result["score"], "factors": result["factors"], "events": events(stay_id),
                "messages": _messages(stay_id), "requests": q("requests", "id"),
                "alerts": [a | {"ack": bool(a["ack"])} for a in q("alerts", "id")], "has_case": bool(q("cases", "stay_id"))}


@app.post("/api/stays/{stay_id}/case")
def case(stay_id: int):
    """Учебный кейс по проживанию с алертом или эскалацией: генерируется один раз, дальше отдаётся из БД."""
    s = _stay(stay_id)
    _, saved = _exec("SELECT data, created_at FROM cases WHERE stay_id = ?", (stay_id,))
    if saved:
        return json.loads(saved[0]["data"]) | {"stay_id": stay_id, "created_at": saved[0]["created_at"]}
    evs = events(stay_id)
    if not any(e["type"] in ("alert", "escalation") for e in evs):
        raise HTTPException(409, "Кейс строится только по проживанию с алертом или эскалацией")
    try:
        data = cases.generate(s, _messages(stay_id), evs, refresh(stay_id))
    except Exception as e:  # ключ, модель, сеть, формат
        raise HTTPException(502, f"LLM недоступна: {type(e).__name__}")
    created_at = _now()
    _exec("INSERT OR IGNORE INTO cases (stay_id, created_at, data) VALUES (?, ?, ?)",
          (stay_id, created_at, json.dumps(data, ensure_ascii=False)))
    return data | {"stay_id": stay_id, "created_at": created_at}


@app.get("/api/requests")
def requests():
    _, rows = _exec("SELECT * FROM requests ORDER BY id DESC")
    t = now()
    for r in rows:
        end = datetime.fromisoformat(r["closed_at"]) if r["closed_at"] else t
        r["overdue"] = end > datetime.fromisoformat(r["created_at"]) + timedelta(minutes=r["sla_minutes"])
    return rows


@app.post("/api/requests/{request_id}/start")
def start_request(request_id: int):
    """Взять заявку в работу: new → in_progress."""
    _, rows = _exec("SELECT * FROM requests WHERE id = ?", (request_id,))
    if not rows:
        raise HTTPException(404, "Заявка не найдена")
    if rows[0]["status"] != "new":
        raise HTTPException(409, "Заявка уже в работе или закрыта")
    _exec("UPDATE requests SET status = 'in_progress' WHERE id = ?", (request_id,))
    return rows[0] | {"status": "in_progress"}


class CloseIn(BaseModel):
    csat: int | None = Field(None, ge=1, le=5)


@app.post("/api/requests/{request_id}/close")
def close_request(request_id: int, body: CloseIn | None = None):
    csat = body.csat if body else None
    _, rows = _exec("SELECT * FROM requests WHERE id = ?", (request_id,))
    if not rows:
        raise HTTPException(404, "Заявка не найдена")
    r = rows[0]
    if r["status"] in ("done", "cancelled"):
        raise HTTPException(409, "Заявка уже закрыта")
    closed_at = now().isoformat(timespec="seconds")
    _exec("UPDATE requests SET status = 'done', closed_at = ?, csat = ? WHERE id = ?", (closed_at, csat, request_id))
    score = None
    if r["stay_id"]:
        log(r["stay_id"], "request_closed", {"request_id": request_id, "department": r["department"]})
        if csat:
            log(r["stay_id"], "csat", {"request_id": request_id, "csat": csat})
        score = refresh(r["stay_id"])["score"]
    return r | {"status": "done", "closed_at": closed_at, "csat": csat, "gji": score}


@app.get("/api/alerts")
def alerts():
    _, rows = _exec("SELECT a.*, s.room, s.guest_name FROM alerts a JOIN stays s ON s.id = a.stay_id ORDER BY a.id DESC")
    return [r | {"ack": bool(r["ack"])} for r in rows]


@app.post("/api/alerts/{alert_id}/ack")
def ack_alert(alert_id: int):
    _, rows = _exec("SELECT id FROM alerts WHERE id = ?", (alert_id,))
    if not rows:
        raise HTTPException(404, "Алерт не найден")
    _exec("UPDATE alerts SET ack = 1, acked_at = ? WHERE id = ?", (_now(), alert_id))
    return {"id": alert_id, "ack": True}


@app.get("/api/analytics/heatmap")
def heatmap():
    _, cells = _exec(
        "SELECT stage, department, COUNT(*) AS count, ROUND(AVG(sentiment < ?), 2) AS negative_share "
        "FROM messages WHERE role = 'user' GROUP BY stage, department", (gji.NEGATIVE_BELOW,))
    return {"stages": STAGES, "departments": DEPARTMENT_NAMES, "cells": cells}


@app.get("/api/analytics/sla")
def sla():
    _, rows = _exec(
        "SELECT department, COUNT(*) AS total, SUM(closed_at IS NOT NULL) AS closed, "
        "ROUND(AVG((julianday(closed_at) - julianday(created_at)) * 1440), 1) AS avg_close_minutes, "
        "ROUND(AVG((julianday(COALESCE(closed_at, ?)) - julianday(created_at)) * 1440 > sla_minutes), 2) AS breach_share, "
        "ROUND(AVG(csat), 2) AS avg_csat "
        "FROM requests WHERE status != 'cancelled' GROUP BY department ORDER BY department",
        (now().isoformat(timespec="seconds"),))
    return rows


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("API_PORT") or 8000))

"""Инструменты консьержа (tool calling в формате OpenAI) и заявки в SQLite."""
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "kosmos.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS stays (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    room        TEXT NOT NULL,
    guest_name  TEXT NOT NULL,
    check_in    TEXT NOT NULL,                   -- YYYY-MM-DD
    check_out   TEXT NOT NULL,                   -- YYYY-MM-DD; проживание активно, пока check_out >= сегодня
    stage       TEXT NOT NULL DEFAULT 'проживание',  -- текущий этап CJM: этап последнего сообщения гостя
    synthetic   INTEGER NOT NULL DEFAULT 0       -- 1 — сгенерировано симулятором (app/simulate.py)
);
CREATE TABLE IF NOT EXISTS requests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    stay_id     INTEGER REFERENCES stays(id),
    room        TEXT NOT NULL,
    type        TEXT NOT NULL,
    details     TEXT NOT NULL DEFAULT '',
    urgency     TEXT NOT NULL DEFAULT 'normal',  -- low | normal | high
    department  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new',     -- new | in_progress | done | cancelled
    created_at  TEXT NOT NULL,
    sla_minutes INTEGER NOT NULL,
    closed_at   TEXT,
    csat        INTEGER                          -- 1–5, ставится при закрытии
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    stay_id     INTEGER NOT NULL REFERENCES stays(id),
    role        TEXT NOT NULL,                   -- user | assistant
    text        TEXT NOT NULL,
    ts          TEXT NOT NULL,
    stage       TEXT,                            -- разметка, только у сообщений гостя
    intent      TEXT,
    sentiment   REAL,                            -- от -1 до 1
    department  TEXT,
    tool_calls  TEXT                             -- JSON [{name, arguments, result}], у ответа консьержа
);
-- единый журнал: message | request_created | request_closed | sla_breach | csat | escalation | alert
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    stay_id     INTEGER REFERENCES stays(id),
    type        TEXT NOT NULL,
    ts          TEXT NOT NULL,
    data        TEXT NOT NULL DEFAULT '{}'       -- JSON
);
CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    stay_id     INTEGER NOT NULL REFERENCES stays(id),
    reason      TEXT NOT NULL,
    gji         INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    ack         INTEGER NOT NULL DEFAULT 0,
    acked_at    TEXT
);
-- учебный кейс для персонала по проживанию с инцидентом (app/cases.py), генерируется один раз
CREATE TABLE IF NOT EXISTS cases (
    stay_id     INTEGER PRIMARY KEY REFERENCES stays(id),
    created_at  TEXT NOT NULL,
    data        TEXT NOT NULL                    -- JSON {title, situation, problem, scenario, questions}
);
"""

# тип заявки → (служба, SLA в минутах); первые 7 гость может создать через create_request
DEPARTMENTS = {
    "cleaning": ("Хозяйственная служба", 30),
    "amenities": ("Хозяйственная служба", 15),
    "laundry": ("Прачечная", 240),
    "engineer": ("Инженерная служба", 30),
    "minibar": ("Служба питания", 30),
    "room_service": ("Служба питания", 45),
    "other": ("Ресепшен", 30),
    "restaurant": ("Ресторан «Совет №7»", 60),
    "late_checkout": ("Ресепшен", 30),
    "taxi": ("Консьерж-служба", 15),
    "escalation": ("Дежурный менеджер", 10),
}
GUEST_TYPES = list(DEPARTMENTS)[:7]
DEPARTMENT_NAMES = list(dict.fromkeys(d for d, _ in DEPARTMENTS.values()))

ACTIVE_STAY = "SELECT id FROM stays WHERE room = ? AND check_out >= ? ORDER BY id DESC LIMIT 1"  # (room, сегодня)


def now():
    """Текущее время прототипа. TIME_SHIFT_MINUTES в окружении сдвигает часы (проверка SLA, симулятор); читается на каждый вызов."""
    return datetime.now() + timedelta(minutes=float(os.getenv("TIME_SHIFT_MINUTES") or 0))


def _exec(sql, args=()):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as con, con:
        con.row_factory = sqlite3.Row
        con.executescript(SCHEMA)
        # БД ранних этапов создана без этих колонок
        for table, col, kind in (("requests", "stay_id", "INTEGER"), ("requests", "csat", "INTEGER"), ("messages", "tool_calls", "TEXT"),
                                 ("stays", "synthetic", "INTEGER NOT NULL DEFAULT 0")):
            if col not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        cur = con.execute(sql, args)
        return cur.lastrowid, [dict(r) for r in cur.fetchall()]


def _add(room, type, details, urgency="normal"):
    department, sla = DEPARTMENTS[type]
    if urgency == "high":
        sla = max(5, sla // 2)
    request_id, _ = _exec(
        f"INSERT INTO requests (stay_id, room, type, details, urgency, department, created_at, sla_minutes) VALUES (({ACTIVE_STAY}), ?, ?, ?, ?, ?, ?, ?)",
        (str(room), now().date().isoformat(), str(room), type, details, urgency, department, now().isoformat(timespec="seconds"), sla),
    )
    return {"request_id": request_id, "department": department, "sla_minutes": sla, "status": "new"}


def _minutes(hhmm):
    h, _, m = str(hhmm).strip().partition(":")
    return int(h) * 60 + int(m or 0)


def create_request(room, type, details, urgency="normal"):
    return _add(room, type if type in GUEST_TYPES else "other", details, urgency)


def request_status(room, request_id=None):
    # только заявки текущего проживания: прошлый гость этого номера не виден. Без проживания (CLI) — заявки номера без stay_id
    sql = f"SELECT id, type, details, department, status, created_at, sla_minutes FROM requests WHERE room = ? AND stay_id IS ({ACTIVE_STAY})"
    args = (str(room), str(room), now().date().isoformat())
    if request_id:
        _, rows = _exec(sql + " AND id = ?", (*args, int(request_id)))
    else:
        _, rows = _exec(sql + " AND status IN ('new', 'in_progress') ORDER BY id DESC LIMIT 5", args)
    for r in rows:
        r["minutes_waiting"] = int((now() - datetime.fromisoformat(r["created_at"])).total_seconds() // 60)
    return {"requests": rows} if rows else {"error": "Заявок не найдено"}


def book_restaurant(room, time, persons):
    if not 12 * 60 <= _minutes(time) <= 23 * 60:
        return {"error": "Ресторан «Совет №7» принимает брони с 12:00 до 23:00"}
    if not 1 <= int(persons) <= 20:
        return {"error": "Бронь через чат — от 1 до 20 гостей, для больших компаний нужен отдел мероприятий"}
    result = _add(room, "restaurant", f"Стол на {persons} перс., сегодня в {time}")
    return result | {"note": "Ресторан подтвердит бронь"}


def late_checkout(room, time):
    t = _minutes(time)
    if not 12 * 60 < t <= 24 * 60:
        return {"error": "Поздний выезд — это выезд после 12:00 и до 24:00"}
    tariff = "бесплатно" if t <= 14 * 60 else "50% стоимости номера" if t <= 18 * 60 else "100% стоимости номера"
    result = _add(room, "late_checkout", f"Поздний выезд до {time}, тариф: {tariff}")
    return result | {"tariff": tariff, "note": "Зависит от наличия номеров, ресепшен подтвердит"}


def order_taxi(room, destination, time="сейчас"):
    # заглушка: в пилоте здесь интеграция с агрегатором такси
    return _add(room, "taxi", f"Такси до «{destination}», время: {time}")


def escalate(room, reason):
    return _add(room, "escalation", reason, "high")


FUNCS = {f.__name__: f for f in (create_request, request_status, book_restaurant, late_checkout, order_taxi, escalate)}


def run_tool(room, name, arguments):
    try:
        return FUNCS[name](room, **json.loads(arguments or "{}"))
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def _fn(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


TOOLS = [
    _fn("create_request", "Создать заявку в службу отеля: уборка (cleaning), принадлежности — полотенца, фен, утюг, чайник (amenities), "
        "прачечная (laundry), неисправность в номере (engineer), мини-бар (minibar), еда в номер (room_service), прочее (other).",
        {"type": {"type": "string", "enum": GUEST_TYPES},
         "details": {"type": "string", "description": "Что именно нужно, своими словами гостя"},
         "urgency": {"type": "string", "enum": ["low", "normal", "high"], "description": "high — если мешает проживанию прямо сейчас"}},
        ["type", "details"]),
    _fn("request_status", "Статус заявок гостя. Без request_id вернёт все открытые заявки номера.",
        {"request_id": {"type": "integer"}}, []),
    _fn("book_restaurant", "Забронировать стол в ресторане «Совет №7» на сегодня.",
        {"time": {"type": "string", "description": "Время ЧЧ:ММ"}, "persons": {"type": "integer"}}, ["time", "persons"]),
    _fn("late_checkout", "Запросить поздний выезд сегодня.",
        {"time": {"type": "string", "description": "До какого времени, ЧЧ:ММ"}}, ["time"]),
    _fn("order_taxi", "Заказать такси от главного входа отеля: сейчас или заранее, в том числе на завтра.",
        {"destination": {"type": "string"}, "time": {"type": "string", "description": "Когда подать: «сейчас», ЧЧ:ММ или «завтра ЧЧ:ММ»"}},
        ["destination"]),
    _fn("escalate", "Передать обращение дежурному менеджеру: жалоба, недовольство, опасная ситуация или вопрос, на который нет ответа в базе знаний.",
        {"reason": {"type": "string", "description": "Суть проблемы кратко"}}, ["reason"]),
]


if __name__ == "__main__":  # python -m app.tools --reset — пустая БД перед демо или симулятором (схема создастся при первом запросе)
    if sys.argv[1:] != ["--reset"]:
        raise SystemExit("Использование: python -m app.tools --reset — удалить data/kosmos.db")
    DB_PATH.unlink(missing_ok=True)
    print(f"БД удалена: {DB_PATH}")

"""Индекс пути гостя (Guest Journey Index, 0–100): объяснимая формула по событиям одного проживания.

Чистые функции: на входе события и текущее время, на выходе индекс и список вкладов. БД здесь не трогаем.
"""
from datetime import datetime, timedelta

# Все коэффициенты формулы — здесь
BASE = 80
NEGATIVE_BELOW = -0.2   # сообщение гостя негативное, если sentiment ниже порога
NEGATIVE_WEIGHT = 20    # штраф за негатив = 20 × sentiment: −0.5 → −10, −1 → −20
REPEAT = -10            # негатив в службу, куда гость уже обращался с заявкой или жалобой
SLA_BREACH = -15        # заявка закрыта позже SLA или открыта дольше SLA
ESCALATION = -15        # консьерж передал обращение дежурному менеджеру
ON_TIME_CLOSE = 5       # заявка закрыта в пределах SLA
CSAT = {4: 3, 5: 6}     # оценка гостя → бонус
ALERT_BELOW = 50
PROBLEM_INTENTS = {"заявка", "жалоба"}


def _factor(kind, delta, text, ts, **extra):
    return {"kind": kind, "delta": delta, "text": text, "ts": ts, **extra}


def compute(events, now):
    """events: [{type, ts, data}] по возрастанию ts (ts — ISO-строка), now: datetime.
    Возвращает {"score": int, "factors": [{kind, delta, text, ts[, request_id]}]}, первый фактор — база."""
    factors = [_factor("base", BASE, "Стартовое значение", "")]
    created, closed, problem_departments = {}, {}, set()
    for e in events:
        d, ts = e["data"], e["ts"]
        if e["type"] == "message":
            if d["sentiment"] < NEGATIVE_BELOW:
                quote = d["text"] if len(d["text"]) <= 60 else d["text"][:57] + "..."
                factors.append(_factor("negative", round(NEGATIVE_WEIGHT * d["sentiment"]),
                                       f"Негатив ({d['sentiment']:+.1f}): «{quote}»", ts))
                if d["department"] in problem_departments:
                    factors.append(_factor("repeat", REPEAT, f"Повтор проблемы: {d['department']}", ts))
            if d["intent"] in PROBLEM_INTENTS:
                problem_departments.add(d["department"])
        elif e["type"] == "request_created":
            created[d["request_id"]] = (ts, d)
            problem_departments.add(d["department"])
        elif e["type"] == "request_closed":
            closed[d["request_id"]] = ts
        elif e["type"] == "csat" and d["csat"] in CSAT:
            factors.append(_factor("csat", CSAT[d["csat"]], f"Оценка гостя {d['csat']} по заявке #{d['request_id']}", ts,
                                   request_id=d["request_id"]))
        elif e["type"] == "escalation":
            factors.append(_factor("escalation", ESCALATION, f"Эскалация менеджеру: {d['reason']}", ts))

    # SLA считается лениво: открытая заявка старше SLA — уже нарушение, планировщик не нужен
    for rid, (ts, d) in created.items():
        deadline = datetime.fromisoformat(ts) + timedelta(minutes=d["sla_minutes"])
        end = closed.get(rid)
        where = f"заявка #{rid} ({d['department']}, SLA {d['sla_minutes']} мин)"
        if (datetime.fromisoformat(end) if end else now) > deadline:
            factors.append(_factor("sla_breach", SLA_BREACH, f"Нарушен SLA: {where}",
                                   deadline.isoformat(timespec="milliseconds"), request_id=rid))
        elif end:
            factors.append(_factor("on_time", ON_TIME_CLOSE, f"Закрыта в срок: {where}", end, request_id=rid))

    factors.sort(key=lambda f: f["ts"])
    return {"score": max(0, min(100, sum(f["delta"] for f in factors))), "factors": factors}


def alert_reason(result, since=""):
    """Причина алерта (текст главного фактора) или None.
    Алерт — если индекс ниже порога или была эскалация, причём по факторам новее since:
    времени, когда менеджер подтвердил прошлый алерт (всё до этого он уже видел)."""
    fresh = [f for f in result["factors"] if f["delta"] < 0 and f["ts"] > since]
    if fresh and (result["score"] < ALERT_BELOW or any(f["kind"] == "escalation" for f in fresh)):
        return min(reversed(fresh), key=lambda f: f["delta"])["text"]  # при равных штрафах — самый свежий
    return None

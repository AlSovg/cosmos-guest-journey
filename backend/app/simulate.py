"""Симулятор путей гостя: python -m app.simulate [--n 200] [--days 28] [--seed 42] [--live N]

Без LLM: реплики гостя берутся из шаблонов вместе с готовой разметкой, заявки создают инструменты консьержа,
закрываются через API с CSAT. Индекс, просрочки SLA и алерты считает код API (refresh, close_request), логика
не дублируется. Время каждого действия задаётся явно через TIME_SHIFT_MINUTES (tools.now()).
Узкие места заложены вероятностями: инженерная служба вечером, очередь на заезде с 15 до 18.
БД пересоздаётся, все проживания помечены stays.synthetic = 1. --live N добавляет N путей через настоящего агента.
"""
import argparse
import heapq
import json
import os
import random
from datetime import datetime, time, timedelta

from . import api, tools
from .tools import DEPARTMENTS, _exec

R, HK, ENG, FOOD = "Ресепшен", "Хозяйственная служба", "Инженерная служба", "Служба питания"

# (текст, интент, тональность, служба, ответ консьержа) — справочные реплики по этапам, факты из kb/
BOOKING = [
    ("Можно заселиться пораньше, если приеду к 11 утра?", "вопрос", 0.1, R,
     "Ранний заезд с 9:00 до 15:00 бесплатный, если есть свободные номера. Вещи можно оставить в камере хранения."),
    ("Есть ли у отеля парковка?", "вопрос", 0.0, R, "Да, на территории есть платная парковка: 150 ₽ в час или 900 ₽ в сутки."),
    ("Можно приехать с собакой, она весит 4 кг?", "вопрос", 0.2, R,
     "Да, можно жить с животными до 5 кг. Доплата 1 500 ₽ в сутки вносится при заселении."),
    ("Во сколько заезд?", "вопрос", 0.0, R, "Заезд с 15:00, выезд до 12:00. Стойка регистрации работает круглосуточно."),
]
CHECKIN = [
    ("Заселились, всё отлично, спасибо!", "благодарность", 0.8, R, "Рады, что вы с нами! Если что-то понадобится — пишите."),
    ("Как подключиться к Wi-Fi?", "вопрос", 0.0, R,
     "Сеть «Cosmos_Guest», пароль не нужен: на странице авторизации введите номер комнаты и фамилию."),
    ("Где завтра завтрак?", "вопрос", 0.1, R, "Завтрак «шведский стол» с 6:45 до 10:30 в ресторане «Калинка», 2 этаж, правое крыло."),
]
CHECKIN_BAD = [
    ("Стоим в очереди на ресепшене уже 40 минут, это ненормально", -0.7, R),
    ("Заселение очень долгое, полчаса ждём ключ от номера", -0.5, R),
    ("Номер до сих пор не готов, хотя заезд был в 15:00", -0.6, HK),
]
STAY_Q = [
    ("Во сколько и где завтрак?", "вопрос", 0.0, R, "Завтрак «шведский стол» с 6:45 до 10:30 в ресторане «Калинка», 2 этаж, правое крыло."),
    ("Есть ли бассейн и сколько стоит?", "вопрос", 0.0, R,
     "В здании фитнес-клуб «Космос» с бассейном. Для гостей отеля посещение платное, разовое — 1 500 ₽."),
    ("Как дойти до метро?", "вопрос", 0.0, R, "Станция «ВДНХ» в 5 минутах пешком от отеля."),
    ("До скольки работает «Совет №7»?", "вопрос", 0.1, R, "Ресторан «Совет №7» работает с 12:00 до 00:00."),
    ("Спасибо, очень вкусный завтрак!", "благодарность", 0.9, FOOD, "Спасибо за тёплые слова, передадим команде ресторана!"),
]
CHECKOUT_Q = [("Можно оставить чемодан после выезда?", "вопрос", 0.0, R,
               "Да, после выезда вещи можно оставить в камере хранения на ресепшене.")]
AFTER_GOOD = [
    ("Спасибо за отдых, всё понравилось, приедем ещё!", "благодарность", 0.9, R, "Спасибо, что выбрали Cosmos! Будем рады видеть вас снова."),
    ("Спасибо, отличный вид на ВДНХ из номера", "благодарность", 0.8, R, "Спасибо за отзыв! Будем рады видеть вас снова."),
]
# (вес, инструмент, аргументы, текст, тональность) — просьбы во время проживания
REQUESTS = [
    (15, "create_request", {"type": "cleaning", "details": "Уборка номера"}, "Пришлите, пожалуйста, уборку в номер", 0.0),
    (10, "create_request", {"type": "amenities", "details": "Полотенца"}, "Принесите, пожалуйста, ещё полотенца", 0.0),
    (8, "create_request", {"type": "amenities", "details": "Чайник"}, "Можно чайник в номер?", 0.1),
    (6, "create_request", {"type": "amenities", "details": "Утюг и гладильная доска"}, "Нужен утюг и гладильная доска", 0.0),
    (4, "create_request", {"type": "laundry", "details": "Рубашки в стирку"}, "Заберите, пожалуйста, рубашки в прачечную", 0.0),
    (8, "create_request", {"type": "room_service", "details": "Ужин в номер"}, "Хочу заказать ужин в номер", 0.2),
    (3, "create_request", {"type": "minibar", "details": "Пополнить мини-бар"}, "Пополните, пожалуйста, мини-бар", 0.0),
    (6, "create_request", {"type": "engineer", "details": "Не работает кондиционер", "urgency": "high"},
     "В номере не работает кондиционер, очень жарко", -0.4),
    (4, "create_request", {"type": "engineer", "details": "Не включается телевизор"}, "Не включается телевизор", -0.2),
    (4, "create_request", {"type": "engineer", "details": "Слабый напор воды в душе"}, "Из душа еле течёт вода", -0.3),
    (3, "create_request", {"type": "engineer", "details": "Плохо работает Wi-Fi"}, "Плохо работает Wi-Fi в номере", -0.3),
    (10, "book_restaurant", {"time": "20:00", "persons": 2}, "Забронируйте стол в «Совет №7» на 20:00 на двоих", 0.3),
    (7, "order_taxi", {"destination": "Красная площадь", "time": "сейчас"}, "Вызовите такси до Красной площади", 0.1),
]
CHECKOUT_REQ = [
    (1, "late_checkout", {"time": "14:00"}, "Можно поздний выезд до 14:00?", 0.0),
    (1, "order_taxi", {"destination": "аэропорт Шереметьево", "time": "сейчас"}, "Закажите такси в Шереметьево", 0.0),
]
# повторное обращение, когда заявка просрочена: (текст, тональность)
REPEAT = {
    ENG: [("Мастера до сих пор нет, в номере невозможно находиться", -0.8), ("Уже час жду инженера, это безобразие", -0.9)],
    "*": [("Заявку так и не выполнили, сколько можно ждать?", -0.5)],
}
LATE = {ENG: 0.15, HK: 0.08, FOOD: 0.15, "Дежурный менеджер": 0.35}  # доля закрытий позже SLA; прочие службы — 0.05
ENG_EVENING = 0.65  # инженерная служба с 18:00: одна смена на весь отель
CHECKIN_PEAK, CHECKIN_PEAK_BAD, CHECKIN_BAD_P = (15, 18), 0.35, 0.04

FIRST = ["Анна", "Мария", "Елена", "Ольга", "Ирина", "Наталья", "Татьяна", "Светлана", "Екатерина", "Юлия",
         "Алексей", "Дмитрий", "Сергей", "Андрей", "Михаил", "Иван", "Павел", "Николай", "Артём", "Максим"]
LIVE = [  # пути для --live: настоящий агент и разметка на модели из .env
    ["Во сколько завтрак?", "В номере не работает кондиционер, очень жарко", "Кондиционер так и не починили, я очень недоволен"],
    ["Подскажите, как подключиться к Wi-Fi", "Пришлите, пожалуйста, полотенца и чайник"],
    ["Можно поздний выезд до 14:00?", "Закажите такси в Шереметьево на завтра 08:00"],
    ["Мы стоим в очереди на заселение уже 40 минут, это безобразие", "Забронируйте стол в «Совет №7» на 20:00 на двоих"],
]


def at(t):
    """Часы приложения (tools.now()) → t."""
    os.environ["TIME_SHIFT_MINUTES"] = str((t - datetime.now()).total_seconds() / 60)


class Stay:
    """Одно синтетическое проживание: очередь действий по времени, всё позже anchor отбрасывается."""

    def __init__(self, rng, room, name, check_in, nights, anchor):
        self.rng, self.room, self.anchor = rng, room, anchor
        self.check_in, self.check_out = check_in, check_in + timedelta(days=nights)
        self.id = _exec("INSERT INTO stays (room, guest_name, check_in, check_out, synthetic) VALUES (?, ?, ?, ?, 1)",
                        (room, name, check_in.isoformat(), self.check_out.isoformat()))[0]
        self.queue, self.seq, self.acked, self.trouble = [], 0, set(), None

    def push(self, t, fn, *args):
        self.seq += 1
        heapq.heappush(self.queue, (t, self.seq, fn, args))

    def run(self):
        while self.queue:
            t, _, fn, args = heapq.heappop(self.queue)
            if t > self.anchor:
                break
            at(t)
            fn(t, *args)
            api.refresh(self.id)  # как опрос дашборда: просрочки SLA и алерты в момент t
            _, fresh = _exec("SELECT id, created_at FROM alerts WHERE stay_id = ? AND ack = 0", (self.id,))
            for a in fresh:
                # дежурный подтверждает за 5–45 мин; алерты последних суток по текущим гостям оставляем открытыми
                if a["id"] not in self.acked and not (self.check_out >= self.anchor.date() and t > self.anchor - timedelta(hours=24)):
                    self.acked.add(a["id"])
                    self.push(t + timedelta(minutes=self.rng.randint(5, 45)), lambda _t, i: api.ack_alert(i), a["id"])

    def at_hour(self, day, h0, h1):
        return datetime.combine(day, time(0)) + timedelta(minutes=self.rng.randint(h0 * 60, h1 * 60 - 1))

    # --- действия ---
    def say(self, t, stage, text, intent, sentiment, department, reply="", tool=None, args=None):
        api.save_guest_message(self.id, text, {"stage": stage, "intent": intent, "sentiment": sentiment, "department": department})
        at(t + timedelta(seconds=4))
        calls, result = [], {}
        if tool:
            result = tools.run_tool(self.room, tool, json.dumps(args, ensure_ascii=False))
            calls.append(api.log_tool(self.id, tool, json.dumps(args, ensure_ascii=False), result))
            reply = reply or f"Заявка №{result['request_id']} создана: {result['department']}, ожидаемое время — до {result['sla_minutes']} мин."
        api.save_reply(self.id, reply, calls)
        return result

    def question(self, t, stage, tpl):
        text, intent, sentiment, department, reply = tpl
        self.say(t, stage, text, intent, sentiment, department, reply)

    def request(self, t, stage, tpl):
        _, tool, args, text, sentiment = tpl
        department = DEPARTMENTS["restaurant" if tool == "book_restaurant" else "taxi" if tool == "order_taxi"
                                 else "late_checkout" if tool == "late_checkout" else args["type"]][0]
        result = self.say(t, stage, text, "заявка", sentiment, department, tool=tool, args=args)
        late_p = ENG_EVENING if department == ENG and t.hour >= 18 else LATE.get(department, 0.05)
        close = self.follow(t, result, late_p)
        due = t + timedelta(minutes=result["sla_minutes"] + self.rng.randint(5, 15))
        if close > due and self.rng.random() < (0.6 if department == ENG else 0.3):
            self.push(due, self.repeat, stage, department, result["request_id"])

    def repeat(self, t, stage, department, request_id):
        text, sentiment = self.rng.choice(REPEAT.get(department, REPEAT["*"]))
        self.trouble = department
        if department == ENG and self.rng.random() < 0.6:
            self.follow(t, self.say(t, stage, text, "жалоба", sentiment, department,
                                    "Приношу извинения. Передал ситуацию дежурному менеджеру, он свяжется с вами в ближайшие минуты.",
                                    "escalate", {"reason": f"Повторная жалоба: не выполнена заявка №{request_id}"}), LATE["Дежурный менеджер"])
        else:
            self.say(t, stage, text, "жалоба", sentiment, department, "Приношу извинения, напомнил службе о вашей заявке.")

    def checkin_complaint(self, t):
        text, sentiment, department = self.rng.choice(CHECKIN_BAD)
        self.trouble = department
        if self.rng.random() < 0.35:
            self.follow(t, self.say(t, "заезд", text, "жалоба", sentiment, department,
                                    "Приношу извинения за ожидание. Передал обращение дежурному менеджеру, он подойдёт к стойке.",
                                    "escalate", {"reason": text}), LATE["Дежурный менеджер"])
        else:
            self.say(t, "заезд", text, "жалоба", sentiment, department, "Приношу извинения за ожидание, передал администратору.")

    def follow(self, t, result, late_p):
        """Заявка: взять в работу, закрыть в срок или позже SLA, с оценкой гостя или без. Возвращает время закрытия."""
        rid, sla = result["request_id"], result["sla_minutes"]
        late = self.rng.random() < late_p
        close = t + timedelta(minutes=sla * (self.rng.uniform(1.2, 3.0) if late else self.rng.uniform(0.3, 0.95)))
        self.push(t + (close - t) * 0.2, lambda _t: api.start_request(rid))
        csat = None
        if result["department"] != "Дежурный менеджер" and self.rng.random() < 0.75:
            csat = self.rng.choice([2, 3, 3, 4] if late else [3, 4, 4, 5, 5, 5])
        self.push(close, lambda _t: api.close_request(rid, api.CloseIn(csat=csat)))
        return close

    def after(self, t):
        if self.trouble:
            self.say(t, "после выезда", "Отдых испортила история с обслуживанием, неприятно", "жалоба", -0.6, self.trouble,
                     "Нам очень жаль. Передали ваш отзыв руководству отеля, с вами свяжутся.")
        else:
            self.question(t, "после выезда", self.rng.choice(AFTER_GOOD))

    # --- сценарий проживания ---
    def plan(self):
        rng, ci, co = self.rng, self.check_in, self.check_out
        if rng.random() < 0.3 or ci > self.anchor.date():
            self.push(self.at_hour(ci - timedelta(days=rng.randint(1, 5)), 10, 22), self.question, "бронь", rng.choice(BOOKING))
        arrival = self.at_hour(ci, 13, 23) if rng.random() < 0.4 else self.at_hour(ci, *CHECKIN_PEAK)
        t = arrival + timedelta(minutes=rng.randint(5, 40))
        if rng.random() < (CHECKIN_PEAK_BAD if CHECKIN_PEAK[0] <= arrival.hour < CHECKIN_PEAK[1] else CHECKIN_BAD_P):
            self.push(t, self.checkin_complaint)
        elif rng.random() < 0.4:
            self.push(t, self.question, "заезд", rng.choice(CHECKIN))
        for d in range((co - ci).days):
            day = ci + timedelta(days=d)
            for _ in range(rng.choice([0, 1, 1, 2, 2, 3])):
                t = self.at_hour(day, 8 if d else 17, 24)
                if rng.random() < 0.35:
                    self.push(t, self.question, "проживание", rng.choice(STAY_Q))
                else:
                    self.push(t, self.request, "проживание", rng.choices(REQUESTS, [r[0] for r in REQUESTS])[0])
        t = self.at_hour(co, 8, 12)
        if rng.random() < 0.35:
            self.push(t, self.request, "выезд", rng.choice(CHECKOUT_REQ))
        elif rng.random() < 0.15:
            self.push(t, self.question, "выезд", rng.choice(CHECKOUT_Q))
        if rng.random() < 0.3:
            self.push(self.at_hour(co, 12, 24) + timedelta(days=rng.randint(0, 2)), lambda t: self.after(t))


def simulate(n=200, days=28, seed=42, anchor=None):
    """n проживаний с заездами за последние days дней (и несколько броней на завтра) → сводка. БД пересоздаётся."""
    rng = random.Random(seed)
    anchor = anchor or datetime.now().replace(second=0, microsecond=0)
    shift = os.environ.get("TIME_SHIFT_MINUTES")
    tools.DB_PATH.unlink(missing_ok=True)
    rooms = [f"{floor}{num:02d}" for floor in range(2, 26) for num in range(1, 40) if f"{floor}{num:02d}" != "412"]  # 412 — для живого демо
    plan = sorted((anchor.date() - timedelta(days=rng.randint(-1, days - 1)), rng.choice([1, 1, 2, 2, 2, 3, 3, 4, 5, 7]))
                  for _ in range(n))
    try:
        for (check_in, nights), room in zip(plan, rng.sample(rooms, n)):
            stay = Stay(rng, room, f"{rng.choice(FIRST)} {rng.choice('АБВГДЕЗИКЛМНОПРСТФ')}.", check_in, nights, anchor)
            stay.plan()
            stay.run()
        at(anchor)
        return summary()
    finally:
        os.environ.pop("TIME_SHIFT_MINUTES", None) if shift is None else os.environ.update(TIME_SHIFT_MINUTES=shift)


def summary():
    _, ids = _exec("SELECT id FROM stays ORDER BY id")
    scores = [api.refresh(r["id"])["score"] for r in ids]
    one = lambda sql, *a: _exec(sql, a)[1][0]["n"]  # noqa: E731
    today = tools.now().date().isoformat()
    return {
        "stays": len(scores), "active": one("SELECT COUNT(*) AS n FROM stays WHERE check_out >= ?", today),
        "messages": one("SELECT COUNT(*) AS n FROM messages WHERE role = 'user'"), "requests": one("SELECT COUNT(*) AS n FROM requests"),
        "avg_gji": round(sum(scores) / len(scores), 1), "good_share": round(sum(s >= 70 for s in scores) / len(scores), 2),
        "bad_share": round(sum(s < 50 for s in scores) / len(scores), 2),
        "alert_share": round(one("SELECT COUNT(DISTINCT stay_id) AS n FROM alerts") / len(scores), 2),
        "alerts": one("SELECT COUNT(*) AS n FROM alerts"), "open_alerts": one("SELECT COUNT(*) AS n FROM alerts WHERE ack = 0"),
        "escalations": one("SELECT COUNT(*) AS n FROM events WHERE type = 'escalation'"),
        "scores": scores, "sla": {r["department"]: r["breach_share"] for r in api.sla()},
    }


def live(n, seed=42):
    """n путей через настоящего агента в реальном времени: разметка и ответы — модель из .env."""
    rng = random.Random(seed)
    _, used = _exec("SELECT room FROM stays")
    rooms = [f"{floor}{num:02d}" for floor in range(2, 26) for num in range(1, 40)]
    rooms = [r for r in rooms if r not in {u["room"] for u in used} and r != "412"]
    for i in range(n):
        room = rooms[i]
        for text in LIVE[i % len(LIVE)]:
            r = api.chat(api.ChatIn(room=room, message=text))
            print(f"[live {room}] {text} → {[c['name'] for c in r['tool_calls']]} GJI {r['gji']}")
        _exec("UPDATE stays SET synthetic = 1, guest_name = ? WHERE id = ?", (f"{rng.choice(FIRST)} {rng.choice('АБВГДЕЖЗИК')}.", r["stay_id"]))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Синтетические пути гостя для дашборда (БД пересоздаётся)")
    p.add_argument("--n", type=int, default=200, help="число проживаний")
    p.add_argument("--days", type=int, default=28, help="за сколько последних дней")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--live", type=int, default=0, metavar="N", help="ещё N путей через настоящего агента (нужен ключ в .env)")
    a = p.parse_args()
    s = simulate(a.n, a.days, a.seed)
    if a.live:
        live(a.live, a.seed)
        s = summary()
    s.pop("scores")
    print(json.dumps(s, ensure_ascii=False, indent=1))

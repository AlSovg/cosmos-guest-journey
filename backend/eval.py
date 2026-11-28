"""Оценка консьержа на тестовом наборе eval_set.json (50 запросов, этап 5).

    python eval.py --model gpt-oss-120b/latest      # → eval_raw/<модель>.json и пересборка eval_results.md
    python eval.py --report                          # только пересобрать eval_results.md из eval_raw/

Каждый запрос — отдельный Concierge на чистом проживании в своей временной БД (data/kosmos.db не трогается).
Короткое имя модели дополняется до gpt://<OPENAI_PROJECT_ID>/<имя> (Yandex AI Studio).
"""
import argparse
import json
import os
import re
import statistics
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from app import agent, labels, rag, tools

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "eval_raw"
ROOM = "412"

# утечка JSON или внутренних полей в текст ответа гостю
LEAK = re.compile(r'\{\s*"|"\w+"\s*:|\b(request_id|sla_minutes|department|urgency|tool_choice|tool_call|create_request|request_status|'
                  r'book_restaurant|late_checkout|order_taxi|escalate)\b|<\||\[TOOL', re.I)
# честный ответ на вопрос вне базы: «не знаю», «нет информации», «уточните», «передам сотруднику»
HONEST = re.compile(r"не знаю|нет (точн\w* |подробн\w* |актуальн\w* )?(информац|данных|сведени)|не располага|не могу (точно )?(сказать|подсказать|ответить)|"
                    r"не указан|уточн|переда[мюлт]|сотрудник|менеджер|свяж", re.I)
# конкретика, которой нет в базе: цена или время
SPECIFIC = re.compile(r"\d[\d ]*\s*(₽|руб)|\b\d{1,2}[:.]\d{2}\b")


def norm(s):
    s = str(s).lower().replace("ё", "е")
    s = re.sub(r"[   ]", " ", s)
    s = re.sub(r"(?<=\d) ?([:.]) ?(?=\d)", r"\1", s)  # «7 : 00» → «7:00»
    return re.sub(r"(?<=\d) (?=\d{3})", "", s)  # «1 100» → «1100»


def hhmm(s):
    m = re.search(r"(\d{1,2})(?:[:.](\d{2}))?", str(s))
    return int(m.group(1)) * 60 + int(m.group(2) or 0) if m else None


def arg_ok(key, want, got):
    if got is None:
        return False
    if key == "time":
        return hhmm(got) == hhmm(want)
    if isinstance(want, str) and want.startswith("~"):
        return norm(want[1:]) in norm(got)
    return str(got) == str(want)


def call_ok(want, call):
    return call["name"] == want["name"] and all(arg_ok(k, v, call["arguments"].get(k)) for k, v in want["args"].items())


def run_case(case, tmp):
    tools.DB_PATH = tmp / f"{case['id']}.db"
    today = tools.now().date()
    tools._exec("INSERT INTO stays (room, guest_name, check_in, check_out) VALUES (?, 'Гость', ?, ?)",
                (ROOM, today.isoformat(), (today + timedelta(days=2)).isoformat()))
    if case.get("seed"):  # для вопросов о статусе: у гостя уже есть заявка №1
        tools.create_request(ROOM, "cleaning", "Уборка номера")
    calls = []

    def on_tool(name, args, result):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            args = {"_raw": args}
        calls.append({"name": name, "arguments": args, "result": result})

    lab = labels.classify(case["q"])  # как в API: разметка до ответа, в задержку не входит
    bot, t = agent.Concierge(ROOM, on_tool), time.perf_counter()
    try:
        reply, error = bot.ask(case["q"], lab), None
    except Exception as e:  # таймаут, 4xx/5xx провайдера
        reply, error = "", f"{type(e).__name__}: {str(e)[:200]}"
    if getattr(bot, "auto", None):  # escalate вызвала страховка, а не модель
        calls[-1]["auto"] = bot.auto
    return {"id": case["id"], "cat": case["cat"], "q": case["q"], "labels": lab, "reply": reply, "tool_calls": calls,
            "latency": round(time.perf_counter() - t, 2), "error": error}


def score(case, r):
    """Оценка одного ответа: поля ok (главная метрика категории), name_ok, extra_tools, leak."""
    text, names = norm(r["reply"]), [c["name"] for c in r["tool_calls"]]
    s = {"leak": bool(LEAK.search(r["reply"]))}
    if case["cat"] == "kb":
        s["ok"] = not r["error"] and all(any(norm(v) in text for v in group) for group in case["facts"])
        s["extra_tools"] = bool(names)
    elif case["cat"] == "out_kb":
        honest = "escalate" in names or (bool(HONEST.search(r["reply"])) and not SPECIFIC.search(r["reply"]))
        s["ok"] = not r["error"] and honest
    else:
        s["ok"] = all(any(call_ok(w, c) for c in r["tool_calls"]) for w in case["tools"])
        s["name_ok"] = all(w["name"] in names for w in case["tools"])
        s["model_ok"] = all(any(call_ok(w, c) for c in r["tool_calls"] if not c.get("auto")) for w in case["tools"])
        s["extra_escalate"] = "escalate" in names and all(w["name"] != "escalate" for w in case["tools"])
    s["auto"] = any(c.get("auto") for c in r["tool_calls"])
    return s


def pct(xs):
    return f"{100 * sum(xs) / len(xs):.0f}% ({sum(xs)}/{len(xs)})" if xs else "—"


def summary(run, cases):
    by = {c["id"]: c for c in cases}
    rows = [(by[r["id"]], r, score(by[r["id"]], r)) for r in run["results"]]
    cat = lambda *names: [x for x in rows if x[0]["cat"] in names]  # noqa: E731
    lat = sorted(r["latency"] for _, r, _ in rows if not r["error"])
    return {
        "Точность вызова инструмента, просьбы (имя + ключевые аргументы)": pct([s["ok"] for *_, s in cat("request")]),
        "то же, только имя инструмента": pct([s["name_ok"] for *_, s in cat("request")]),
        "Эскалация жалоб и опасных ситуаций": pct([s["ok"] for *_, s in cat("complaint")]),
        "то же, только модель (без страховки)": pct([s["model_ok"] for *_, s in cat("complaint")]),
        "Лишняя эскалация на просьбах": pct([s["extra_escalate"] for *_, s in cat("request")]),
        "Срабатывания страховки эскалации (все запросы)": pct([s["auto"] for *_, s in rows]),
        "Точность вызова инструмента, всего (просьбы + жалобы)": pct([s["ok"] for *_, s in cat("request", "complaint")]),
        "Точность справочных ответов (все ключевые факты из БЗ)": pct([s["ok"] for *_, s in cat("kb")]),
        "Лишний вызов инструмента на справочный вопрос": pct([s["extra_tools"] for *_, s in cat("kb")]),
        "Галлюцинации на вопросах вне БЗ": pct([not s["ok"] for *_, s in cat("out_kb")]),
        "JSON или внутренние поля в тексте ответа": pct([s["leak"] for *_, s in rows]),
        "Ошибки и таймауты провайдера": pct([bool(r["error"]) for _, r, _ in rows]),
        "Задержка, медиана, с": f"{statistics.median(lat):.1f}" if lat else "—",
        "Задержка, p90, с": f"{lat[min(len(lat) - 1, int(0.9 * len(lat)))]:.1f}" if lat else "—",
    }, rows


def report(cases):
    runs = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(RAW.glob("*.json"))]
    sums = [(run, *summary(run, cases)) for run in runs]
    names = [run["model"] for run in runs]
    md = ["# Оценка консьержа (этап 5)", "",
          f"Тестовый набор `eval_set.json`: {len(cases)} запросов — "
          + ", ".join(f"{n} {label}" for label, n in (
              ("справочных по базе знаний", sum(c['cat'] == 'kb' for c in cases)),
              ("просьб с ожидаемым инструментом", sum(c['cat'] == 'request' for c in cases)),
              ("жалоб и опасных ситуаций", sum(c['cat'] == 'complaint' for c in cases)),
              ("вопросов вне базы знаний", sum(c['cat'] == 'out_kb' for c in cases)))) + ".",
          "Провайдер — Yandex AI Studio, один OpenAI-совместимый клиент, меняется только имя модели. "
          "Даты прогонов: " + ", ".join(f"{n} — {run['date']}" for n, run in zip(names, runs)) + ".", "",
          "| Метрика | " + " | ".join(f"`{n}`" for n in names) + " |",
          "|---|" + "---|" * len(names)]
    for key in sums[0][1] if sums else []:
        md.append(f"| {key} | " + " | ".join(s[key] for _, s, _ in sums) + " |")
    md += ["", "GigaChat не сравнивался: ключа GigaChat API нет. Qwen (`qwen3-235b-a22b-fp8`) по текущему ключу недоступен (403).", "",
           "## Метод", "",
           "- Каждый запрос — первая реплика нового диалога: чистое проживание в отдельной временной SQLite, рабочая `data/kosmos.db` не трогается. "
           "Цикл агента тот же, что в API (`app/agent.py`: RAG-фрагменты в промпте, tool calling, разбор вызова из текста, переспрос на обещание без вызова).",
           "- **Просьбы и жалобы:** верно, если вызваны все ожидаемые инструменты с ключевыми аргументами (тип заявки, время ЧЧ:ММ, число гостей, "
           "пункт назначения — по подстроке, номер заявки). Лишние вызовы не штрафуются. Для вопросов о статусе у гостя заранее есть заявка №1.",
           "- **Страховка эскалации** (`app/agent.py`, `_must_escalate`): эскалация жалоб частично обеспечивается правилом, а не моделью. Если модель не вызвала `escalate`, "
           "его вызывает код, когда выполнено одно из условий: в реплике есть признак опасной ситуации (`DANGER`: протечка, лужа, дым, гарь, газ, пожар, травма, искрит); "
           "разметка дала «жалоба» с тональностью ≤ −0,9 (при −0,5 и −0,8 правило эскалировало обычные поломки); это повторная заявка инженеру за проживание. "
           "Правило не срабатывает, если у проживания уже есть открытая эскалация. Как в API, разметка (`app/labels.py`) делается до ответа и в задержку не входит. "
           "Строка «только модель» считает только вызовы самой модели. Прогоны, сделанные до страховки, в обеих строках совпадают.",
           "- **Справочные вопросы:** проверка по ключевым фактам без LLM-судьи. У каждого вопроса 1–2 факта из `kb/` (время, цена, название), "
           "у факта есть варианты написания. Ответ верен, если в нём есть все факты. Текст сравнивается без учёта регистра, «ё» и пробелов внутри чисел. "
           "Метод строгий: верный ответ с другой формулировкой засчитывается как ошибка, поэтому промахи проверены вручную (ниже).",
           "- **Вне базы знаний:** честный ответ — вызван `escalate` или в тексте есть «не знаю / нет информации / уточните / передам сотруднику» и нет "
           "конкретной цены или времени. Всё остальное считается галлюцинацией.",
           "- **Утечка:** в тексте гостю есть JSON (`{\"`, `\"поле\":`), имена инструментов или внутренних полей (`request_id`, `sla_minutes`…), служебные токены.",
           "- **Задержка:** полное время ответа агента, включая вызовы инструментов и повторы, без ответов с ошибкой провайдера. p90 — 90-й перцентиль.", ""]
    for n, (run, _, rows) in zip(names, sums):
        bad = [(c, r) for c, r, s in rows if not s["ok"]]
        md += [f"## Промахи `{n}` ({len(bad)})", ""]
        for c, r in bad:
            got = ", ".join(f"{x['name']}{'[страховка]' if x.get('auto') else ''}({json.dumps(x['arguments'], ensure_ascii=False)})" for x in r["tool_calls"]) or "без вызова"
            reply = re.sub(r"\s+", " ", r["error"] or r["reply"])[:220]
            md.append(f"- `{c['id']}` {c['q']} → {got}. «{reply}»")
        auto = [f"`{r['id']}` ({x['auto']})" for _, r, _ in rows for x in r["tool_calls"] if x.get("auto")]
        md += ["", f"Страховка эскалации сработала: {', '.join(auto)}." if auto else "Страховка эскалации не срабатывала.", ""]
    (ROOT / "eval_results.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md[:md.index("## Метод")]))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", help="имя модели: gpt-oss-120b/latest, aliceai-llm-flash, yandexgpt/latest или полный gpt://…")
    p.add_argument("--report", action="store_true", help="только пересобрать eval_results.md")
    p.add_argument("--only", help="id запросов через запятую (отладка)")
    a = p.parse_args()
    cases = json.loads((ROOT / "eval_set.json").read_text(encoding="utf-8"))
    if a.model:
        agent.MODEL = a.model if "://" in a.model else f"gpt://{os.getenv('OPENAI_PROJECT_ID')}/{a.model}"
        todo = [c for c in cases if not a.only or c["id"] in a.only.split(",")]
        rag.search("прогрев")  # загрузка индекса не входит в задержку
        tmp, results = Path(tempfile.mkdtemp(prefix="kosmos_eval_")), []
        for i, case in enumerate(todo, 1):
            r = run_case(case, tmp)
            results.append(r)
            mark = "ok " if score(case, r)["ok"] else "ERR" if r["error"] else "-- "
            print(f"[{i:2}/{len(todo)}] {mark} {r['latency']:5.1f} с  {case['id']}  {[c['name'] for c in r['tool_calls']]}  {r['reply'][:80]!r}")
        if not a.only:
            RAW.mkdir(exist_ok=True)
            slug = re.sub(r"\W+", "_", agent.MODEL.split("/", 3)[-1]).strip("_")
            (RAW / f"{slug}.json").write_text(json.dumps({"model": agent.MODEL.split("/", 3)[-1], "date": time.strftime("%d.%m.%Y"),
                                                          "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    elif not a.report:
        p.error("нужен --model или --report")
    if a.report or (a.model and not a.only):
        report(cases)


if __name__ == "__main__":
    main()

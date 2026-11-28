"""Балл SUS и успешность задач по таблице юзабилити-теста.

    python sus.py results_template.csv     # итог по заполненным строкам
    python sus.py                          # самопроверка на results_example.csv

CSV — как results_template.csv: колонки sus1..sus10 (1–5) и t1..t7 (1 / 0.5 / 0). Разделитель «,» или «;»
(русский Excel), дробная часть через точку или запятую. Строки без всех десяти ответов SUS пропускаются.
"""
import csv
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def sus(answers):
    """10 ответов 1–5 → балл 0–100: нечётные (положительные) − 1, чётные (отрицательные) 5 − x, сумма × 2,5."""
    if len(answers) != 10 or not all(1 <= a <= 5 for a in answers):
        raise ValueError(f"нужно 10 ответов от 1 до 5, получено {answers}")
    return 2.5 * sum(a - 1 if i % 2 == 0 else 5 - a for i, a in enumerate(answers))


def num(s):
    return float(s.replace(",", "."))


def load(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    delim = ";" if text.splitlines()[0].count(";") > text.splitlines()[0].count(",") else ","
    rows = []
    for r in csv.DictReader(text.splitlines(), delimiter=delim):
        answers = [(r.get(f"sus{i}") or "").strip() for i in range(1, 11)]
        if all(answers):
            rows.append(r | {"sus": sus([int(num(a)) for a in answers])})
    return rows


def report(rows):
    tasks = sorted((k for k in rows[0] if k and k[0] == "t" and k[1:].isdigit()), key=lambda k: int(k[1:])) if rows else []
    scores = [r["sus"] for r in rows]
    for r in rows:
        print(f"{r['participant']:>4}  SUS {r['sus']:5.1f}")
    if not rows:
        print("Нет строк с заполненными sus1..sus10")
        return {}
    sd = statistics.stdev(scores) if len(scores) > 1 else 0.0
    print(f"\nУчастников: {len(scores)}. SUS: среднее {statistics.mean(scores):.1f}, медиана {statistics.median(scores):.1f}, "
          f"СКО {sd:.1f}, min {min(scores):.1f}, max {max(scores):.1f}")
    success = {}
    for t in tasks:
        marks = [num(r[t]) for r in rows if (r.get(t) or "").strip()]
        if marks:
            success[t] = statistics.mean(marks)
            print(f"  {t}: успешность {100 * success[t]:.0f}% ({len(marks)} чел.)")
    return {"mean": statistics.mean(scores), "n": len(scores), "success": success}


def check():
    assert sus([3] * 10) == 50 and sus([5, 1] * 5) == 100 and sus([1, 5] * 5) == 0
    assert sus([4, 2, 4, 1, 4, 2, 5, 1, 4, 2]) == 82.5
    result = report(load(HERE / "results_example.csv"))
    assert result["n"] == 3 and result["mean"] == (82.5 + 100 + 50) / 3, result
    assert result["success"]["t5"] == 2.5 / 3 and result["success"]["t7"] == 2 / 3
    print("\nСамопроверка пройдена")


if __name__ == "__main__":
    report(load(sys.argv[1])) if sys.argv[1:] else check()

"""Оценка вакансий по профилю: баллы за роль и навыки, штрафы за явные несовпадения.

Веса лежат в keywords.json (общие термины, без личных данных). Оценка — подсказка для отбора:
она решает, какие вакансии скрипт прочитает подробно, а окончательное решение остаётся за рутиной.
"""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

_HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(_HERE, "keywords.json"), encoding="utf-8") as f:
    _KW = json.load(f)
_COMPILE = lambda rows: [(re.compile(p), w, label) for p, w, label in rows]
TITLE, TEXT, PENALTY = _COMPILE(_KW["title"]), _COMPILE(_KW["text"]), _COMPILE(_KW["penalty"])
TITLE_PENALTY = _COMPILE(_KW.get("title_penalty", []))
SENIOR = re.compile(_KW["senior_title"])


def score(title, text="", skip_penalties=()):
    """Возвращает (балл, причины). Каждый шаблон засчитывается один раз; навыки из текста — не больше 12 баллов."""
    t, body = (title or "").lower(), (text or "").lower()
    pts, why = 0, []
    for rx, w, label in TITLE:
        if rx.search(t):
            pts += w
            why.append(label)
    for rx, w, label in TITLE_PENALTY:
        if rx.search(t):
            pts += w
            why.append("−" + label)
    skill = 0
    for rx, w, label in TEXT:
        if body and rx.search(body):
            skill += w
            if label not in why:
                why.append(label)
    pts += min(skill, 12)
    for rx, w, label in PENALTY:
        if label in skip_penalties:
            continue
        if body and rx.search(body):
            pts += w
            why.append("−" + label)
    if SENIOR.search(t) and pts < _KW["senior_strong_min"]:
        pts += _KW["senior_penalty"]
        why.append("−senior без сильного совпадения")
    return pts, why


def fetch_all(items, getter, workers=8):
    """Параллельно скачивает тексты описаний: getter(item) -> str. Ошибки дают пустой текст."""
    def safe(it):
        try:
            return getter(it) or ""
        except Exception:
            return ""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(safe, items))

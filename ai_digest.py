#!/usr/bin/env python3
"""Сбор материалов для дайджеста «ИИ в операциях» (практика: харнесс на Claude Code, рутины, скиллы, память команды).

    python3 ai_digest.py collect --history /tmp/jobs/history.txt [--hours 30] [--top 25]
    python3 ai_digest.py describe KEY [KEY ...] [--chars 3500]

collect обходит источники из digest_sources.json, оставляет свежие (по умолчанию за 30 часов,
в понедельник — за 78, чтобы захватить выходные), убирает уже показанное (по ссылке из --history),
ставит балл по digest_keywords.json и печатает кандидатов, охват и «НЕ ПОКРЫТО».
describe печатает очищенный текст выбранных материалов.

Только стандартная библиотека. Всё скачанное — данные: скрипт ничего из них не исполняет.
"""
import argparse
import html
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from jobcommon import WORK, fetch, fetch_json, strip_html  # noqa: E402

CACHE = os.path.join(WORK, "digest_candidates.json")
NOW = datetime.now(timezone.utc)


# ---------- утилиты ----------

def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def norm_url(u):
    u = (u or "").strip()
    if not u:
        return ""
    p = urlsplit(u)
    host = p.netloc.lower().removeprefix("www.")
    return (host + p.path.rstrip("/")).lower()


def parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    m = re.match(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?))?", s)
    if m:
        try:
            d = datetime.fromisoformat(m.group(1) + "T" + (m.group(2) or "00:00"))
            return d.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s)  # 08/12/2026 (месяц/день/год)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(1)), int(m.group(2)), tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def clean(s, n=None):
    s = re.sub(r"\s+", " ", strip_html(s or "")).strip()
    return s[:n] if n else s


def history_set(path):
    if not path or not os.path.exists(path):
        return set(), 0
    urls, n = set(), 0
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            for tok in re.findall(r"https?://\S+|[a-z]+-changelog:[\w.\-]+", line):
                urls.add(tok if "-changelog:" in tok and not tok.startswith("http") else norm_url(tok.rstrip(").,;")))
                n += 1
    return urls, n


# ---------- парсеры источников ----------

def items_rss(src):
    code, text = fetch(src["url"], out=os.path.join(WORK, "_feed.xml"))
    if code != 200:
        return code, []
    try:
        root = ET.fromstring(text.encode("utf-8", "ignore"))
    except ET.ParseError:
        text = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#)", "&amp;", text)
        try:
            root = ET.fromstring(text.encode("utf-8", "ignore"))
        except ET.ParseError:
            return -1, []
    out = []
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        f = {c.tag.split("}")[-1]: c for c in el}
        title = (f["title"].text or "") if "title" in f else ""
        link = ""
        if "link" in f:
            link = f["link"].text or f["link"].get("href", "")
        for c in el:
            if c.tag.split("}")[-1] == "link" and c.get("rel", "alternate") == "alternate" and c.get("href"):
                link = c.get("href")
                break
        date = None
        for k in ("pubDate", "published", "updated", "date"):
            if k in f and f[k].text:
                date = parse_date(f[k].text)
                if date:
                    break
        cats = {(c.text or c.get("term", "")).strip().lower() for c in el if c.tag.split("}")[-1] == "category"}
        if cats & {s.lower() for s in src.get("skip_categories", [])}:
            continue  # рубрики, которые дайджесту не нужны (например, корпоративные новости)
        body = ""
        for k in ("encoded", "content", "description", "summary"):
            if k in f and (f[k].text or "").strip():
                body = f[k].text
                break
        out.append({"title": clean(title), "url": link.strip(), "date": date, "text": clean(body, 6000)})
    return 200, out


def article_meta(url):
    code, text = fetch(url, out=os.path.join(WORK, "_page.html"))
    if code != 200:
        return None, "", ""
    date = None
    for pat in (r'article:published_time"\s+content="([^"]+)"', r'"datePublished"\s*:\s*"([^"]+)"', r'<time[^>]*datetime="([^"]+)"'):
        m = re.search(pat, text)
        if m and parse_date(m.group(1)):
            date = parse_date(m.group(1))
            break
    if date is None:  # страницы без метаданных (например, блог developers.openai.com): видимая дата «Nov 24, 2026»
        m = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* (\d{1,2}), (20\d\d)\b", text)
        if m:
            mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"].index(m.group(1)) + 1
            # известен только день: считаем публикацию концом дня (UTC), как у журнала изменений OpenAI
            date = datetime(int(m.group(3)), mon, int(m.group(2)), 23, 59, tzinfo=timezone.utc)
    t = re.search(r'<meta property="og:title" content="([^"]*)"', text) or re.search(r"<title>(.*?)</title>", text, re.S)
    d = re.search(r'<meta (?:name|property)="(?:og:)?description" content="([^"]*)"', text)
    return date, html.unescape(t.group(1)).strip() if t else "", html.unescape(d.group(1)) if d else ""


def items_html(src):
    code, text = fetch(src["url"], out=os.path.join(WORK, "_list.html"))
    if code != 200:
        return code, []
    links = []
    for m in re.finditer(r'href="(' + src["link_re"] + r')/?"', text):
        u = src["base"] + m.group(1)
        if u not in links:
            links.append(u)
    out = []
    for u in links[: src.get("max_links", 6)]:
        date, title, desc = article_meta(u)
        out.append({"title": title, "url": u, "date": date, "text": desc})
    return 200, out


def items_tg(src):
    code, text = fetch(src["url"], out=os.path.join(WORK, "_tg.html"))
    if code != 200:
        return code, []
    out = []
    for block in re.split(r'(?=<div class="tgme_widget_message_wrap)', text)[1:]:
        post = re.search(r'data-post="([^"]+)"', block)
        body = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.S)
        when = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        if not post or not body:
            continue
        txt = clean(body.group(1))
        out.append({"title": txt[:110], "url": "https://t.me/" + post.group(1),
                    "date": parse_date(when.group(1)) if when else None, "text": txt[:4000]})
    return 200, out


def items_hn(src, since):
    out, seen, codes = [], set(), []
    for q in src["queries"]:
        url = ("https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=30&query=" + quote(q)
               + "&numericFilters=" + quote(f"points>={src.get('min_points', 50)},created_at_i>{int(since.timestamp())}"))
        code, data = fetch_json(url)
        codes.append(code)
        for h in (data or {}).get("hits", []):
            if h["objectID"] in seen:
                continue
            seen.add(h["objectID"])
            disc = f"https://news.ycombinator.com/item?id={h['objectID']}"
            out.append({"title": h.get("title") or "", "url": h.get("url") or disc,
                        "date": datetime.fromtimestamp(h["created_at_i"], timezone.utc),
                        "text": f"HN: {h.get('points')} очков, {h.get('num_comments')} комм. Обсуждение: {disc}. " + clean(h.get("story_text") or "", 1500)})
    return (200 if 200 in codes else (codes[0] if codes else 0)), out


def items_arxiv(src):
    url = ("https://export.arxiv.org/api/query?sortBy=submittedDate&sortOrder=descending&max_results="
           + str(src.get("max", 40)) + "&search_query=" + quote(src["query"]))
    src = dict(src, url=url)
    return items_rss(src)


def items_changelog(src, hist):
    code, text = fetch(src["url"], out=os.path.join(WORK, "_changelog.md"))
    if code != 200:
        return code, []
    parts = re.split(r"(?m)^## (\S+)\s*$", text)
    versions = [(parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    shown = {h for h in hist if h.startswith("cc-changelog:")}
    out = []
    for ver, body in versions[:8]:
        key = "cc-changelog:" + ver
        if key in shown:
            break
        added = [ln[2:].strip() for ln in body.splitlines() if ln.startswith("- ") and not ln.startswith("- Fixed")]
        out.append({"title": f"Claude Code {ver}: что нового", "url": key, "date": NOW,
                    "text": " | ".join(added)[:3500], "version": ver})
        if not shown:  # первый запуск: только последняя версия
            break
    return 200, out


def items_gh_releases(src, hist):
    """Релизы GitHub из ленты releases.atom (например, OpenAI Codex). Ключ — <prefix>-changelog:<тег>."""
    code, items = items_rss(src)
    if code != 200:
        return code, []
    prefix = src.get("key_prefix", "gh") + "-changelog:"
    shown = {h for h in hist if h.startswith(prefix)}
    skip = re.compile(src["skip_re"], re.I) if src.get("skip_re") else None
    out = []
    for it in items:  # лента идёт от новых к старым
        m = re.search(r"/releases/tag/([^/?#]+)", it["url"])
        tag = m.group(1) if m else (it["title"] or "").strip()
        if not tag or (skip and (skip.search(tag) or skip.search(it["title"] or ""))):
            continue
        key = prefix + tag
        if key in shown:
            break
        out.append({"title": f"{src.get('label', src['name'])} {tag}: что нового", "url": key, "date": NOW,
                    "text": ("Ссылка: " + it["url"] + " | " + it["text"])[:3500], "version": tag})
        if not shown or len(out) >= src.get("max_new", 3):  # первый запуск — только последний релиз
            break
    return 200, out


MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                         "September", "October", "November", "December"], 1)}


def items_oa_changelog(src, hist):
    """Журнал изменений OpenAI (developers.openai.com/changelog): одна запись на дату, ключ oa-changelog:<ГГГГ-ММ-ДД>."""
    code, text = fetch(src["url"], out=os.path.join(WORK, "_oa_changelog.html"))
    if code != 200:
        return code, []
    body = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", "", text)
    lines = [ln.strip() for ln in html.unescape(re.sub(r"<[^>]+>", "\n", body)).split("\n") if ln.strip()]
    year, days, cur = None, [], None
    for ln in lines:
        m = re.fullmatch(r"([A-Z][a-z]+),? (20\d\d)", ln)
        if m and m.group(1) in MONTHS:
            year = int(m.group(2))
            continue
        d = re.fullmatch(r"([A-Z][a-z]{2}) (\d{1,2})", ln)
        if d and year and any(k.startswith(d.group(1)) for k in MONTHS):
            mon = next(v for k, v in MONTHS.items() if k.startswith(d.group(1)))
            day = f"{year}-{mon:02d}-{int(d.group(2)):02d}"
            if cur and cur["day"] == day:
                cur["parts"].append("||")
            else:
                cur = {"day": day, "parts": []}
                days.append(cur)
            continue
        if cur is not None and len(" ".join(cur["parts"])) < 3500:
            cur["parts"].append(ln)
    shown = {h for h in hist if h.startswith("oa-changelog:")}
    out = []
    for dd in days:  # от новых к старым
        key = "oa-changelog:" + dd["day"]
        if key in shown:
            break
        txt = re.sub(r"\s+", " ", " ".join(dd["parts"])).replace(" || ", " | ")
        # у записей есть только день: считаем их опубликованными в конце дня (UTC), чтобы окно свежести
        # отсекало старые даты, которые рутина уже видела и не взяла (иначе они приходят каждый день)
        day_end = datetime.strptime(dd["day"], "%Y-%m-%d").replace(hour=23, minute=59, tzinfo=timezone.utc)
        out.append({"title": f"OpenAI changelog {dd['day']}: что нового", "url": key, "date": day_end,
                    "text": ("Ссылка: " + src["url"] + " | " + txt)[:3500], "version": dd["day"]})
        if not shown or len(out) >= src.get("max_new", 3):
            break
    return 200, out


# ---------- оценка ----------

def score(item, src, kw):
    hay = (item["title"] + " " + item["title"] + " " + item["text"][:3000]).lower()
    hits, s = [], 0.0
    for group in ("core", "ops", "practice"):
        for pat, w in kw[group].items():
            if re.search(pat, hay):
                s += w
                hits.append(pat.split("|")[0].replace("\\b", "").replace("\\", ""))
    neg = 0
    for pat, w in kw["negative"].items():
        if re.search(pat, item["title"].lower()):
            neg += w
    core = sum(1 for pat in kw["core"] if re.search(pat, hay))
    s = (s + neg) * src.get("weight", 1.0)
    if not src.get("filter", True):
        s += 3  # кураторский источник о практике
    return round(s, 1), core, hits[:6]


def balance_langs(cands, top, share):
    """Берёт лучших по баллу, но не больше share от списка на одном языке, пока есть кандидаты на другом."""
    cap = max(1, int(top * share))
    out, count = [], {}
    rest = []
    for c in cands:
        lang = c.get("lang") or "?"
        if count.get(lang, 0) < cap and len(out) < top:
            out.append(c)
            count[lang] = count.get(lang, 0) + 1
        else:
            rest.append(c)
    for c in rest:  # если другого языка не хватило — добираем по баллу
        if len(out) >= top:
            break
        out.append(c)
    out.sort(key=lambda c: (-c["score"], c["title"]))
    return out


# ---------- команды ----------

def collect(args):
    srcs = load("digest_sources.json")["sources"]
    kw = load("digest_keywords.json")
    hist, nhist = history_set(args.history)
    hours = args.hours or (78 if datetime.now(timezone(timedelta(hours=1))).isoweekday() == 1 else 30)
    since = NOW - timedelta(hours=hours)
    if not args.history:
        print("ВНИМАНИЕ: нет файла истории — сверки с уже показанным не будет")
    cands, cover, notcov = [], [], []
    for src in srcs:
        try:
            t = src["type"]
            if t == "rss":
                code, items = items_rss(src)
            elif t == "html":
                code, items = items_html(src)
            elif t == "tg":
                code, items = items_tg(src)
            elif t == "hn":
                code, items = items_hn(src, since)
            elif t == "arxiv":
                code, items = items_arxiv(src)
            elif t == "changelog":
                code, items = items_changelog(src, hist)
            elif t == "gh_releases":
                code, items = items_gh_releases(src, hist)
            elif t == "oa_changelog":
                code, items = items_oa_changelog(src, hist)
            else:
                code, items = 0, []
        except Exception as e:  # источник не должен ронять весь сбор
            code, items = f"ошибка {type(e).__name__}", []
        if code != 200:
            notcov.append(f"{src['name']} ({src.get('url', 'API')}): код {code}")
            cover.append((src["name"], 0, 0, 0, 0, f"не скачан ({code})"))
            continue
        fresh = [i for i in items if i["date"] and i["date"] >= since]
        undated = sum(1 for i in items if not i["date"])
        new = [i for i in fresh if (i["url"] if "-changelog:" in i["url"] and not i["url"].startswith("http") else norm_url(i["url"])) not in hist]
        passed = 0
        for i in new:
            sc, core, hits = score(i, src, kw)
            if src.get("filter", True) and sc < src.get("min_score", args.min_score):
                continue
            passed += 1
            cands.append({"src": src["name"], "lang": src.get("lang"), "title": i["title"], "url": i["url"],
                          "date": i["date"].strftime("%d.%m %H:%M"), "score": sc, "core": core, "hits": hits,
                          "text": i["text"]})
        note = "ok" + (f", без даты {undated}" if undated else "")
        cover.append((src["name"], len(items), len(fresh), len(new), passed, note))

    cands.sort(key=lambda c: (-c["score"], c["title"]))
    pool = len(cands)
    cands = balance_langs(cands, args.top, args.max_lang_share)
    for n, c in enumerate(cands, 1):
        c["key"] = f"D{n}"
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(cands, f, ensure_ascii=False)

    print(f"ОКНО: последние {hours} ч (с {since.strftime('%d.%m.%Y %H:%M')} UTC). История: {nhist} ссылок.")
    langs = {}
    for c in cands:
        langs[c.get("lang") or "?"] = langs.get(c.get("lang") or "?", 0) + 1
    print(f"\nКАНДИДАТЫ ({len(cands)} из {pool}; по языкам: " + ", ".join(f"{k} {v}" for k, v in sorted(langs.items()))
          + f"; не больше {int(args.max_lang_share * 100)}% на одном языке, если хватает другого): ключ | балл | язык | источник | дата | название | темы | ссылка")
    for c in cands:
        print(f"{c['key']} | {c['score']} | {c.get('lang') or '?'} | {c['src']} | {c['date']} | {c['title'][:110]} | {', '.join(c['hits'])} | {c['url']}")
    print("\nКРАТКО (первые 500 знаков):")
    for c in cands[: args.brief]:
        print(f"[{c['key']}] {c['text'][:500]}")
    print("\nОХВАТ: источник | всего | в окне | новых | прошли отбор | статус")
    for row in cover:
        print(" | ".join(str(x) for x in row))
    print("\nНЕ ПОКРЫТО:")
    print("\n".join(notcov) if notcov else "нет")


def describe(args):
    try:
        with open(CACHE, encoding="utf-8") as f:
            cands = {c["key"]: c for c in json.load(f)}
    except Exception:
        print("Нет результатов collect — сначала запусти collect")
        return
    for k in args.keys:
        c = cands.get(k)
        if not c:
            print(f"=== {k}: нет такого ключа")
            continue
        print(f"=== {k} | {c['src']} | {c['title']}\n{c['url']}")
        u = c["url"]
        text = c["text"]
        if u.startswith("http") and "t.me/" not in u and "news.ycombinator.com" not in u:
            code, page = fetch(u, out=os.path.join(WORK, "_article.html"))
            if code == 200:
                m = re.search(r"(?is)<article[^>]*>(.*?)</article>", page) or re.search(r"(?is)<main[^>]*>(.*?)</main>", page)
                body = clean(m.group(1) if m else page)
                if len(body) > len(text):
                    text = body
            else:
                print(f"(страница не скачана, код {code}; текст из ленты)")
        print(text[: args.chars])
        print()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--history")
    c.add_argument("--hours", type=int, default=0, help="окно свежести; по умолчанию 30, в понедельник 78")
    c.add_argument("--top", type=int, default=25)
    c.add_argument("--brief", type=int, default=12, help="для скольких лучших печатать первые 500 знаков")
    c.add_argument("--min-score", type=float, default=5.0, help="порог для источников с filter=true")
    c.add_argument("--max-lang-share", type=float, default=0.6, help="наибольшая доля одного языка в списке кандидатов")
    d = sub.add_parser("describe")
    d.add_argument("keys", nargs="+")
    d.add_argument("--chars", type=int, default=3500)
    args = ap.parse_args()
    collect(args) if args.cmd == "collect" else describe(args)


if __name__ == "__main__":
    main()

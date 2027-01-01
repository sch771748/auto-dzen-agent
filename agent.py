import os
import re
import json
import hashlib
import textwrap
import requests
import feedparser
from pathlib import Path
from datetime import datetime, timezone
from email.utils import format_datetime
from html import escape
from PIL import Image, ImageDraw, ImageFont

# ===== конфиг =====
SITE_URL   = os.environ.get("SITE_URL",  "https://YOURUSER.github.io/auto-dzen-agent")
SITE_TITLE = os.environ.get("SITE_TITLE","Б/у авто без сюрпризов")
SITE_DESC  = os.environ.get("SITE_DESC", "Проверка и обслуживание подержанных авто")
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
GROQ_MODEL   = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

# RSS-источники (проверь, что у источников есть RSS)
SOURCES = [
    "https://motor.ru/rss/all.rss",
    "https://www.autonews.ru/rss/",
    "https://www.zr.ru/rss/",
    "https://5koleso.ru/feed/",
    "https://www.kolesa.ru/rss",
]

# ключевые слова: отбираем только «авто-б/у и обслуживание»
KEYWORDS = [
    "подержанн", "б/у", "пробег", "проверка авто", "диагностика",
    "obd", "ошибка", "троит", "стук", "гудит", "вариатор", "акпп",
    "дизель", "тормоз", "масло", "фильтр", "свеч", "подвеск",
    "договор купли", "осаго", "учет", "автосалон", "перекуп",
    "двигател", "коробка", "сцеплен", "генератор", "стартер",
    "катализатор", "расход", "ремонт авто", "запчаст",
]

MAX_ARTICLES_PER_RUN = 1

ROOT = Path(__file__).parent
ARTICLES = ROOT / "articles"; ARTICLES.mkdir(exist_ok=True)
COVERS   = ROOT / "covers";   COVERS.mkdir(exist_ok=True)
PROCESSED = ROOT / "processed.json"
FEED = ROOT / "feed.xml"

# ===== утилиты =====
def load_processed():
    if PROCESSED.exists():
        try:
            return set(json.loads(PROCESSED.read_text(encoding="utf-8")))
        except Exception:
            return set()
    return set()

def save_processed(seen):
    PROCESSED.write_text(
        json.dumps(sorted(seen), ensure_ascii=False, indent=2), encoding="utf-8")

def slug_for(title):
    h = hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]
    return f"a-{h}"

def fetch_news():
    items = []
    for url in SOURCES:
        try:
            f = feedparser.parse(url)
            for e in f.entries[:25]:
                title = (getattr(e, "title", "") or "").strip()
                summary = re.sub(r"<[^>]+>", "",
                                 getattr(e, "summary", "") or "").strip()
                link = (getattr(e, "link", "") or "").strip()
                if not title or not link:
                    continue
                blob = f"{title} {summary}".lower()
                if not any(k in blob for k in KEYWORDS):
                    continue
                items.append({
                    "title": title,
                    "summary": summary[:800],
                    "link": link,
                })
        except Exception as ex:
            print(f"[warn] RSS {url}: {ex}")
    return items

# ===== LLM =====
def ask_llm(news):
    prompt = f"""Ты — автоэксперт и мастер-приёмщик. Пишешь для людей, которые покупают или обслуживают подержанный автомобиль.

Тема новости: {news['title']}
Контекст: {news['summary']}

Напиши статью по требованиям:
- Одна узкая ситуация: конкретная модель, узел, ошибка или этап покупки.
- Структура: симптом/проблема → причины → как проверить → сколько стоит (диапазон) → что делать → чек-лист.
- Объём 3000–5000 знаков.
- Заголовок до 80 символов, без эмодзи, БЕЗ точки в конце, не КАПСОМ.
- Разбей на 3–5 разделов с подзаголовками H2.
- Не выдумывай точные цены и характеристики: пиши диапазон и «ориентировочно».
- Не давай опасных инструкций по тормозам/подвеске/рулевому — где нужно, отправляй в сервис.
- Не упоминай Дзен, ИИ и источник новости.
- В конце — короткий вопрос читателю для комментариев.

Верни ТОЛЬКО JSON:
{{
  "title": "итоговый заголовок статьи",
  "category": "Покупка | Диагностика | Обслуживание | Модели | Документы",
  "html": "<p>...</p><h2>...</h2><p>...</p>"
}}"""

    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": GROQ_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.7,
            "response_format": {"type": "json_object"},
        },
        timeout=90,
    )
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])

# ===== обложка =====
def get_font(size, bold=True):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()

def make_cover(title, slug, category=""):
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), "#111827")
    draw = ImageDraw.Draw(img)

    # градиент-фон
    for y in range(H):
        t = y / H
        r = int(17 + (30 - 17) * t)
        g = int(24 + (41 - 24) * t)
        b = int(39 + (59 - 39) * t)
        draw.line([(0, y), (W, y)], fill=(r, g, b))

    # акцентная полоса сверху
    draw.rectangle([0, 0, W, 12], fill="#f59e0b")

    # категория (маленькая)
    if category:
        f_cat = get_font(34, bold=True)
        draw.text((70, 60), category.upper(), font=f_cat, fill="#fbbf24")

    # заголовок: подбираем размер и переносим
    title_font_size = 88
    f_title = get_font(title_font_size, bold=True)
    max_w = W - 140
    while title_font_size > 36:
        f_title = get_font(title_font_size, bold=True)
        words = title.split()
        lines, cur = [], ""
        for w in words:
            test = (cur + " " + w).strip()
            if draw.textlength(test, font=f_title) <= max_w:
                cur = test
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        if len(lines) <= 4:
            break
        title_font_size -= 6

    line_h = title_font_size + 12
    total_h = line_h * len(lines)
    y = (H - total_h) // 2 + 40
    for line in lines:
        w = draw.textlength(line, font=f_title)
        x = (W - w) // 2
        # тень
        draw.text((x + 3, y + 3), line, font=f_title, fill="#000000")
        draw.text((x, y), line, font=f_title, fill="#ffffff")
        y += line_h

    # нижняя плашка
    draw.rectangle([0, H - 60, W, H], fill="#0b1220")
    f_brand = get_font(30, bold=False)
    draw.text((70, H - 48), SITE_TITLE, font=f_brand, fill="#94a3b8")

    out = COVERS / f"{slug}.jpg"
    img.save(out, "JPEG", quality=90, optimize=True)
    return out

# ===== генерация файлов =====
def write_article_html(article):
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{escape(article['title'])}</title>
  <meta name="description" content="{escape(article['title'])}">
</head>
<body>
<article>
  <h1>{escape(article['title'])}</h1>
  {article['html']}
</article>
</body>
</html>"""

def append_to_feed(article, slug, cover_path, when):
    article_url = f"{SITE_URL}/articles/{slug}.html"
    cover_url   = f"{SITE_URL}/covers/{slug}.jpg"
    cover_size  = os.path.getsize(cover_path)

    item = f"""  <item>
    <title>{escape(article['title'])}</title>
    <link>{article_url}</link>
    <guid>{article_url}</guid>
    <pubDate>{format_datetime(when)}</pubDate>
    <category>{escape(article['category'])}</category>
    <enclosure url="{cover_url}" length="{cover_size}" type="image/jpeg"/>
    <content:encoded><![CDATA[{article['html']}]]></content:encoded>
  </item>
"""
    if FEED.exists():
        xml = FEED.read_text(encoding="utf-8")
        xml = xml.replace("</channel>", item + "</channel>")
        FEED.write_text(xml, encoding="utf-8")
        return

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="https://purl.org/rss/1.0/modules/content/">
<channel>
  <title>{escape(SITE_TITLE)}</title>
  <link>{SITE_URL}</link>
  <description>{escape(SITE_DESC)}</description>
  <language>ru</language>
{item}</channel>
</rss>
"""
    FEED.write_text(xml, encoding="utf-8")

# ===== запуск =====
def main():
    print("[start]", datetime.now(timezone.utc).isoformat())
    seen = load_processed()
    news = fetch_news()
    print(f"[news] candidates={len(news)}, seen={len(seen)}")

    created = 0
    for n in news:
        if created >= MAX_ARTICLES_PER_RUN:
            break
        if n["link"] in seen:
            continue
        try:
            article = ask_llm(n)
        except Exception as ex:
            print(f"[llm fail] {ex}")
            continue

        slug = slug_for(article["title"])
        (ARTICLES / f"{slug}.html").write_text(
            write_article_html(article), encoding="utf-8")

        cover_path = make_cover(article["title"], slug, article.get("category", ""))
        append_to_feed(article, slug, cover_path, datetime.now(timezone.utc))

        seen.add(n["link"])
        created += 1
        print(f"[ok] {article['title']}")

    save_processed(seen)
    print(f"[done] created={created}")

if __name__ == "__main__":
    main()

import os
import re
import json
import hashlib
import requests
import feedparser
from pathlib import Path
from datetime import datetime, timezone
from email.utils import format_datetime
from html import escape
from PIL import Image, ImageDraw, ImageFont

# ===== конфиг =====
SITE_URL = os.environ.get(
    "SITE_URL", "https://sch771748.github.io/auto-dzen-agent"
).rstrip("/")
SITE_TITLE = os.environ.get("SITE_TITLE", "Б/у авто без сюрпризов")
SITE_DESC = os.environ.get(
    "SITE_DESC", "Проверка и обслуживание подержанных автомобилей"
)

GROQ_API_KEY = os.environ["GROQ_API_KEY"]
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")

# RSS-источники
SOURCES = [
    "https://motor.ru/rss/all.rss",
    "https://www.autonews.ru/rss/",
    "https://www.zr.ru/rss/",
    "https://5koleso.ru/feed/",
    "https://www.kolesa.ru/rss",
]

# Ключевые слова: отбираем только релевантные авто-новости
KEYWORDS = [
    "подержанн", "б/у", "пробег", "проверка авто", "диагностика",
    "obd", "ошибка", "троит", "стук", "гудит", "вариатор", "акпп",
    "дизель", "тормоз", "масло", "фильтр", "свеч", "подвеск",
    "договор купли", "осаго", "учет", "автосалон", "перекуп",
    "двигател", "коробка", "сцеплен", "генератор", "стартер",
    "катализатор", "расход", "ремонт авто", "запчаст",
    "внедорожник", "кроссовер", "седан", "универсал", "тюнинг",
    "обвес", "рестайлинг", "поколение", "mitsubishi", "pajero",
    "toyota", "nissan", "hyundai", "kia", "lada", "volkswagen",
    "bmw", "mercedes", "audi", "ford", "skoda", "reno", "duster",
]

MAX_ARTICLES_PER_RUN = 1

ROOT = Path(__file__).parent
ARTICLES = ROOT / "articles"
COVERS = ROOT / "covers"
ARTICLES.mkdir(exist_ok=True)
COVERS.mkdir(exist_ok=True)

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
        json.dumps(sorted(seen), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def slug_for(title):
    h = hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]
    return f"a-{h}"


def clean_text(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def fetch_news():
    items = []
    for url in SOURCES:
        try:
            f = feedparser.parse(url)
            for e in f.entries[:25]:
                title = clean_text(getattr(e, "title", ""))
                summary = clean_text(getattr(e, "summary", ""))[:900]
                link = (getattr(e, "link", "") or "").strip()
                if not title or not link:
                    continue
                blob = f"{title} {summary}".lower()
                if not any(k in blob for k in KEYWORDS):
                    continue
                items.append({
                    "title": title,
                    "summary": summary,
                    "link": link,
                })
        except Exception as ex:
            print(f"[warn] RSS {url}: {ex}")
    return items


def parse_json_response(raw):
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def sanitize_title(title):
    title = clean_text(title)
    title = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", "", title)
    title = title.strip(" .!?—-«»\"'")
    title = re.sub(r"\.\s*$", "", title).strip()
    if len(title) > 80:
        title = title[:77].rstrip() + "…"
    if title.isupper():
        title = title.capitalize()
    return title


def sanitize_html(html):
    html = html or ""
    # запрещаем <br/>-списки с •, заменяем на нормальные <ul>
    html = html.replace("<br/>", " ").replace("<br>", " ")
    html = re.sub(r"[•●▪️]\s*", "", html)
    # убираем пустые абзацы
    html = re.sub(r"<p>\s*</p>", "", html)
    return html.strip()


# ===== LLM =====
def ask_llm(news):
    prompt = f"""Ты — опытный автоэксперт и редактор Дзена. Пишешь полезные и достоверные статьи про подержанные автомобили, обслуживание, ремонт и автоновинки.

Новость-повод:
Заголовок: {news['title']}
Текст: {news['summary']}

Сначала определи тип новости:
1. Тюнинг, обвес, спецверсия, рестайлинг культовой/старой модели → НЕ называй её «новой» и не пиши как про новый автомобиль в салоне.
2. Новая модель или новое поколение → пиши обзор/разбор новинки.
3. Практическая новость про обслуживание, ошибки, покупку б/у → пиши инструкцию/разбор.

Требования к статье:
- Объём: 3000–4500 знаков.
- Заголовок: до 80 символов, без эмодзи, БЕЗ точки в конце, не КАПСОМ.
- 3–5 разделов с подзаголовками H2.
- Списки оформляй ТОЛЬКО тегами <ul><li>...</li></ul>. Не используй символы «•», «●» и <br/> для списков.
- Не придумывай факты, цены, характеристики, тесты и методики, которых нет в новости. Если данных нет — пиши «ориентировочно» или не указывай цифры.
- Никаких бессмысленных фраз и выдуманных «водяных капель», «следов скотча» и т.п.
- Не упоминай Дзен, ИИ и источник новости.
- В конце — короткий вопрос читателю.
- Не пиши «мы протестировали», «в тесте показал», если в новости речь о запуске производства, презентации или анонсе, а не о тест-драйве.
- Не используй часто слова «ориентировочно» и «по предварительным сведениям» — если данных нет, прямо напиши, что характеристики ещё не объявлены.
- Если новость про новый автомобиль, добавь короткий абзац: что это значит для рынка подержанных машин.

Верни ТОЛЬКО JSON:
{{
  "title": "итоговый заголовок статьи",
  "category": "Покупка | Диагностика | Обслуживание | Модели | Новинки",
  "html": "<p>...</p><h2>...</h2><ul><li>...</li></ul>"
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
            "temperature": 0.55,
            "response_format": {"type": "json_object"},
        },
        timeout=90,
    )
    r.raise_for_status()
    raw = r.json()["choices"][0]["message"]["content"]
    data = parse_json_response(raw)

    data["title"] = sanitize_title(data.get("title") or news["title"])
    data["category"] = clean_text(data.get("category") or "Авто")[:40]
    data["html"] = sanitize_html(data.get("html") or "")

    if len(re.sub(r"<[^>]+>", "", data["html"])) < 300:
        raise ValueError("LLM вернула слишком короткий текст")

    return data


# ===== обложка =====
def get_font(size, bold=True):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def make_cover(title, slug, category=""):
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), "#111827")
    draw = ImageDraw.Draw(img)

    # тёмный градиент
    for y in range(H):
        t = y / H
        r = int(15 + (34 - 15) * t)
        g = int(23 + (48 - 23) * t)
        b = int(42 + (72 - 42) * t)
        draw.line([(0, y), (W, y)], fill=(r, g, b))

    # верхняя акцентная полоса
    draw.rectangle([0, 0, W, 14], fill="#f59e0b")

    # категория
    if category:
        f_cat = get_font(34, bold=True)
        draw.text((70, 58), category.upper(), font=f_cat, fill="#fbbf24")

    # подбор размера и переноса заголовка
    max_w = W - 140
    title_font_size = 92
    lines = []
    while title_font_size >= 34:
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

    line_h = title_font_size + 14
    total_h = line_h * len(lines)
    y = max(130, (H - total_h) // 2 + 20)

    for line in lines:
        w = draw.textlength(line, font=f_title)
        x = (W - w) // 2
        draw.text((x + 3, y + 3), line, font=f_title, fill="#000000")
        draw.text((x, y), line, font=f_title, fill="#ffffff")
        y += line_h

    # нижняя плашка
    draw.rectangle([0, H - 66, W, H], fill="#0b1220")
    f_brand = get_font(28, bold=False)
    draw.text((70, H - 50), SITE_TITLE, font=f_brand, fill="#94a3b8")

    out = COVERS / f"{slug}.jpg"
    img.save(out, "JPEG", quality=90, optimize=True)
    return out


# ===== HTML статьи =====
def write_article_html(article):
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{escape(article['title'])}</title>
  <meta name="description" content="{escape(article['title'])}">
  <style>
    :root{{--ink:#0f172a;--muted:#475569;--accent:#d97706;}}
    *{{box-sizing:border-box;}}
    body{{margin:0;background:#f8fafc;color:var(--ink);
      font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
      line-height:1.65;}}
    article{{max-width:760px;margin:0 auto;padding:36px 20px 64px;background:#fff;}}
    h1{{font-size:clamp(1.7rem,4vw,2.5rem);line-height:1.15;letter-spacing:-.02em;margin:0 0 20px;}}
    h2{{font-size:1.35rem;margin:32px 0 12px;color:#111827;}}
    p{{margin:0 0 16px;color:#334155;font-size:1.05rem;}}
    ul{{margin:0 0 18px;padding-left:22px;color:#334155;}}
    li{{margin-bottom:8px;}}
    .cat{{display:inline-block;margin-bottom:14px;padding:4px 10px;border-radius:999px;
      background:#fef3c7;color:#92400e;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;}}
    footer{{margin-top:32px;color:var(--muted);font-size:.9rem;border-top:1px solid #e2e8f0;padding-top:16px;}}
  </style>
</head>
<body>
<article>
  <div class="cat">{escape(article['category'])}</div>
  <h1>{escape(article['title'])}</h1>
  {article['html']}
  <footer>{escape(SITE_TITLE)} — {escape(SITE_DESC)}</footer>
</article>
</body>
</html>"""


def append_to_feed(article, slug, cover_path, when):
    article_url = f"{SITE_URL}/articles/{slug}.html"
    cover_url = f"{SITE_URL}/covers/{slug}.jpg"
    cover_size = os.path.getsize(cover_path)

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
        if "</channel>" in xml:
            xml = xml.replace("</channel>", item + "</channel>")
        else:
            xml += item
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
            write_article_html(article), encoding="utf-8"
        )

        cover_path = make_cover(
            article["title"], slug, article.get("category", "")
        )
        append_to_feed(
            article, slug, cover_path, datetime.now(timezone.utc)
        )

        seen.add(n["link"])
        created += 1
        print(f"[ok] {article['title']}")

    save_processed(seen)
    print(f"[done] created={created}")


if __name__ == "__main__":
    main()

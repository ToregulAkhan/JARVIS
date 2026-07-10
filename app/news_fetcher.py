"""
Сбор новостей из RSS-лент.

Логика:
1. Проходим по всем источникам из settings.RSS_FEEDS
2. Парсим каждую ленту через feedparser
3. Сохраняем в базу только новые новости (дедупликация по ссылке `link`)
"""
import feedparser
from datetime import datetime
from sqlalchemy.orm import Session
from app.models import News
from app.config import settings


def fetch_all_feeds(db: Session) -> list[News]:
    """
    Собирает новости со всех RSS-источников и сохраняет новые в базу.
    Возвращает список только что добавленных новостей (для дальнейшего AI-анализа).
    """
    new_items: list[News] = []

    for feed_url in settings.RSS_FEEDS:
        try:
            parsed = feedparser.parse(feed_url)
        except Exception as e:
            print(f"[news_fetcher] Ошибка парсинга {feed_url}: {e}")
            continue

        source_name = parsed.feed.get("title", feed_url)

        for entry in parsed.entries:
            link = entry.get("link")
            if not link:
                continue

            # Дедупликация: если новость с такой ссылкой уже есть — пропускаем
            exists = db.query(News).filter(News.link == link).first()
            if exists:
                continue

            published_at = datetime.utcnow()
            if entry.get("published_parsed"):
                published_at = datetime(*entry.published_parsed[:6])

            news_item = News(
                source=source_name,
                title=entry.get("title", "").strip(),
                link=link,
                published_at=published_at,
            )
            db.add(news_item)
            new_items.append(news_item)

        db.commit()

    for item in new_items:
        db.refresh(item)

    print(f"[news_fetcher] Добавлено новых новостей: {len(new_items)}")
    return new_items

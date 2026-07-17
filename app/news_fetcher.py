"""
Сбор новостей из RSS-лент.

Логика:
1. Проходим по всем источникам из settings.RSS_FEEDS
2. Скачиваем каждую ленту через requests (с таймаутом)
3. Парсим полученные байты через feedparser
4. Сохраняем в базу только новые новости (дедупликация по ссылке `link`)
"""
import hashlib
import logging
import re
from datetime import datetime, timezone

import feedparser
import requests
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import News
from app.config import settings

logger = logging.getLogger(__name__)


def normalize_title_for_dedup(title: str | None) -> str:
    if not title:
        return ""
    text = title.lower()
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def title_hash(title: str | None) -> str:
    normalized = normalize_title_for_dedup(title)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fetch_feed_bytes(feed_url: str) -> bytes | None:
    """Скачивает RSS-ленту с таймаутом. Возвращает None при любой ошибке сети."""
    try:
        response = requests.get(
            feed_url,
            timeout=settings.RSS_FETCH_TIMEOUT_SECONDS,
            headers={"User-Agent": "Mozilla/5.0 (trading-ai-assistant)"},
        )
        response.raise_for_status()
        return response.content
    except Exception as e:
        logger.warning(f"Не удалось скачать ленту {feed_url}: {e}")
        return None


def fetch_all_feeds(db: Session) -> list[News]:
    """
    Собирает новости со всех RSS-источников и сохраняет новые в базу.
    Возвращает список только что добавленных новостей.
    """
    new_items: list[News] = []

    for feed_url in settings.RSS_FEEDS:
        raw = _fetch_feed_bytes(feed_url)
        if raw is None:
            continue

        try:
            parsed = feedparser.parse(raw)
        except Exception as e:
            logger.warning(f"Ошибка парсинга {feed_url}: {e}")
            continue

        if parsed.bozo and not parsed.entries:
            logger.warning(
                f"Лента {feed_url} не распарсилась корректно (bozo={parsed.bozo})"
            )
            continue

        source_name = parsed.feed.get("title", feed_url)
        feed_added: list[News] = []

        for entry in parsed.entries:
            link = entry.get("link")
            if not link:
                continue

            title = (entry.get("title") or "").strip()
            if not title:
                continue

            normalized_title = normalize_title_for_dedup(title)
            title_signature = title_hash(title)
            exists = (
                db.query(News)
                .filter((News.link == link) | (News.normalized_title_hash == title_signature))
                .first()
            )
            if exists:
                continue

            published_at = _utc_now()
            if entry.get("published_parsed"):
                try:
                    published_at = datetime(*entry.published_parsed[:6])
                except (TypeError, ValueError):
                    published_at = _utc_now()

            news_item = News(
                source=source_name,
                title=title,
                link=link,
                published_at=published_at,
                normalized_title_hash=title_signature,
            )
            db.add(news_item)
            feed_added.append(news_item)

        try:
            db.commit()
            new_items.extend(feed_added)
        except IntegrityError:
            # Гонка с другим потоком / дубликат link
            db.rollback()
            logger.warning(f"Конфликт уникальности при сохранении ленты {feed_url}")

    for item in new_items:
        try:
            db.refresh(item)
        except Exception:
            pass

    logger.info(f"Добавлено новых новостей: {len(new_items)}")
    return new_items

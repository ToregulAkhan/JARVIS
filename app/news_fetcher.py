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

from app.article_fetcher import cap_text, strip_html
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


def extract_entry_summary(entry) -> str | None:
    """Достаёт короткое описание из RSS-записи.

    Раньше это поле выбрасывалось, и в БД оставался только заголовок -
    поэтому AI было нечего разворачивать. Разные ленты кладут текст в
    разные поля (summary / description / content), поэтому пробуем по очереди.
    HTML вырезается, длина ограничивается NEWS_SUMMARY_MAX_CHARS.
    Любая ошибка -> None (новость всё равно сохраняется, как раньше).
    """
    try:
        candidates = [entry.get("summary"), entry.get("description")]
        content = entry.get("content")
        if isinstance(content, (list, tuple)):
            for block in content:
                value = block.get("value") if isinstance(block, dict) else None
                if value:
                    candidates.append(value)

        best = ""
        for candidate in candidates:
            cleaned = strip_html(candidate if isinstance(candidate, str) else None)
            if len(cleaned) > len(best):
                best = cleaned

        if not best:
            return None
        return cap_text(best, settings.NEWS_SUMMARY_MAX_CHARS)
    except Exception as exc:  # описание - бонус, а не причина терять новость
        logger.debug(f"Не удалось извлечь summary из RSS-записи: {exc}")
        return None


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

        for entry in parsed.entries:
            link = entry.get("link")
            if not link:
                continue

            title = (entry.get("title") or "").strip()
            if not title:
                continue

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
                summary=extract_entry_summary(entry),
            )
            db.add(news_item)

            try:
                db.commit()
                new_items.append(news_item)
            except IntegrityError:
                # Гонка с другим потоком / дубликат link
                db.rollback()
                logger.warning(f"Конфликт уникальности при сохранении новости {link}")

    for item in new_items:
        try:
            db.refresh(item)
        except Exception:
            pass

    logger.info(f"Добавлено новых новостей: {len(new_items)}")
    return new_items

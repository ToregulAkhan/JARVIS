"""
Дотягивание полного текста новостной статьи по её ссылке.

Зачем это нужно
---------------
Из RSS в БД раньше попадал только заголовок. Поэтому AI-синтез period-отчёта
разворачивал не богатый материал, а практически пустоту: отсюда короткие
однотипные формулировки, повторяющиеся в трёх секциях подряд. Здесь мы
best-effort достаём тело статьи, чтобы модели было что анализировать: цифры,
уровни, даты, цитаты чиновников.

Гарантии безопасности (бот и сайт не должны стать хуже)
------------------------------------------------------
* Ни одно исключение не выходит наружу: сеть, таймаут, 403, JS-защита,
  не-HTML контент - всё логируется и возвращает None. Вызывающий код тихо
  падает на RSS summary, затем на заголовок (ровно старое поведение).
* trafilatura - ОПЦИОНАЛЬНАЯ зависимость. Если её нет в окружении, работает
  встроенный HTML-стриппер на requests + regex.
* Полностью отключается через NEWS_FULLTEXT_ENABLED=false в .env.
"""
from __future__ import annotations

import html as html_module
import logging
import re

import requests

from app.config import settings

logger = logging.getLogger(__name__)

try:  # опциональная зависимость - качество извлечения заметно выше
    import trafilatura  # type: ignore
except Exception:  # pragma: no cover - зависит от окружения
    trafilatura = None  # type: ignore

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Блоки, в которых текста статьи не бывает никогда.
_DROP_BLOCKS_RE = re.compile(
    r"<(script|style|noscript|svg|form|nav|aside|footer|header)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_LINEBREAK_TAGS_RE = re.compile(
    r"</?(br|p|div|h[1-6]|li|tr|section|article)\b[^>]*>", re.IGNORECASE
)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACES_RE = re.compile(r"[^\S\n]+")
_BLANKS_RE = re.compile(r"\n{3,}")

# Строки-мусор, которые часто остаются после стриппинга разметки.
_JUNK_MARKERS = (
    "cookie",
    "advertisement",
    "all rights reserved",
    "subscribe to continue",
    "sign up for",
    "подпишитесь",
    "реклама",
)

# Короче этого - скорее paywall/заглушка, чем статья.
_MIN_USEFUL_CHARS = 220
# Страховка от гигантских страниц: больше не читаем в память.
_MAX_HTML_BYTES = 2_000_000


def strip_html(raw: str | None) -> str:
    """Грубое, но надёжное извлечение текста из HTML без внешних зависимостей.

    Используется дважды: для очистки RSS-description и как fallback, если
    trafilatura не установлена или ничего не извлекла.
    """
    if not raw:
        return ""

    text = _DROP_BLOCKS_RE.sub(" ", raw)
    text = _LINEBREAK_TAGS_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html_module.unescape(text)
    text = _SPACES_RE.sub(" ", text)

    lines: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            lines.append("")
            continue
        lowered = line.lower()
        # Короткие строки с cookie/рекламными маркерами выбрасываем, длинные
        # оставляем - там слово может быть частью осмысленного текста.
        if len(line) < 120 and any(marker in lowered for marker in _JUNK_MARKERS):
            continue
        lines.append(line)

    return _BLANKS_RE.sub("\n\n", "\n".join(lines)).strip()


def cap_text(text: str, max_chars: int) -> str:
    """Обрезает текст по границе абзаца/предложения, а не посередине слова."""
    suffix = " ..."
    if not text:
        return ""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    if max_chars <= len(suffix):
        return text[:max_chars]
    # Оставляем место под многоточие, чтобы результат гарантированно
    # влезал в max_chars (важно для бюджета контекста промпта).
    head = text[: max_chars - len(suffix)]
    for separator in ("\n\n", ". ", " "):
        cut = head.rfind(separator)
        if cut > len(head) * 0.6:
            return head[:cut].rstrip() + suffix
    return head.rstrip() + suffix


def fetch_article_text(
    link: str | None,
    *,
    timeout: int | None = None,
    max_chars: int | None = None,
) -> str | None:
    """Скачивает страницу и возвращает текст статьи либо None.

    БЛОКИРУЮЩАЯ функция: вызывать только через run_blocking(), иначе
    заблокирует event loop бота.
    """
    if not link or not str(link).lower().startswith(("http://", "https://")):
        return None

    timeout = timeout or settings.NEWS_FULLTEXT_TIMEOUT_SECONDS
    max_chars = max_chars or settings.NEWS_FULLTEXT_MAX_CHARS

    try:
        response = requests.get(
            link,
            timeout=timeout,
            allow_redirects=True,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
            },
        )
        response.raise_for_status()

        content_type = (response.headers.get("Content-Type") or "").lower()
        if content_type and "html" not in content_type and "xml" not in content_type:
            logger.info("full-text пропущен (не HTML: %s): %s", content_type, link)
            return None

        raw_html = response.content[:_MAX_HTML_BYTES].decode(
            response.encoding or "utf-8", errors="replace"
        )
    except Exception as exc:
        # Защита сайта, таймаут, 403/404 - штатная ситуация, а не ошибка бота.
        logger.info("full-text недоступен для %s: %s", link, exc)
        return None

    extracted: str | None = None
    if trafilatura is not None:
        try:
            extracted = trafilatura.extract(
                raw_html,
                url=link,
                include_comments=False,
                include_tables=False,
                favor_precision=True,
            )
        except Exception as exc:  # pragma: no cover - зависит от версии библиотеки
            logger.info("trafilatura не разобрала %s: %s", link, exc)
            extracted = None

    if not extracted or len(extracted.strip()) < _MIN_USEFUL_CHARS:
        fallback = strip_html(raw_html)
        if len(fallback) > len((extracted or "").strip()):
            extracted = fallback

    cleaned = (extracted or "").strip()
    if len(cleaned) < _MIN_USEFUL_CHARS:
        logger.info(
            "full-text слишком короткий (%s симв.), пропускаем: %s", len(cleaned), link
        )
        return None

    return cap_text(cleaned, max_chars)

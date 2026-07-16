import logging
import time
from io import BytesIO

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
import yfinance as yf

from app.config import settings

logger = logging.getLogger(__name__)

_cache: dict = {"image_bytes": None, "rsi_value": None, "status": None, "ts": 0.0}


def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()

    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)

    avg_gain = gain.rolling(period).mean()
    avg_loss = loss.rolling(period).mean()

    # avg_loss == 0 → рынок только рос → RSI = 100
    # avg_gain == avg_loss == 0 → плоская цена → RSI = 50
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    rsi = 100 - (100 / (1 + rs))
    rsi = rsi.mask(avg_loss == 0, 100.0)
    rsi = rsi.mask((avg_gain == 0) & (avg_loss == 0), 50.0)
    return rsi.astype(float)


def generate_rsi_chart(force_refresh: bool = False):
    """
    Возвращает:
    image_bytes, rsi_value, status

    Результат кэшируется на settings.RSI_CACHE_TTL_SECONDS.
    """
    now = time.time()
    cache_age = now - _cache["ts"]

    if (
        not force_refresh
        and _cache["image_bytes"] is not None
        and cache_age < settings.RSI_CACHE_TTL_SECONDS
    ):
        logger.debug(f"Отдаю RSI-график из кэша (возраст {cache_age:.0f}с)")
        return _cache["image_bytes"], _cache["rsi_value"], _cache["status"]

    df = yf.download(
        "GC=F",
        period="30d",
        interval="4h",
        progress=False,
        auto_adjust=True,
    )

    if df.empty:
        raise RuntimeError("Не удалось получить данные по золоту.")

    close = df["Close"]
    if isinstance(close, pd.DataFrame):
        close = close.squeeze(axis=1)

    rsi = calculate_rsi(close)

    last_rsi = rsi.iloc[-1]
    if isinstance(last_rsi, pd.Series):
        last_rsi = last_rsi.iloc[0]

    if pd.isna(last_rsi):
        raise RuntimeError(
            "Недостаточно данных для расчёта RSI (нужно минимум 14 баров)."
        )

    last_rsi = float(last_rsi)

    if last_rsi >= 70:
        status = "🔴 Перекупленность"
    elif last_rsi <= 30:
        status = "🟢 Перепроданность"
    else:
        status = "🟡 Нейтрально"

    fig, (ax_price, ax_rsi) = plt.subplots(2, 1, figsize=(10, 6))

    ax_price.plot(close.index, close.values)
    ax_price.set_title("XAUUSD (Gold)")
    ax_price.grid(True)

    ax_rsi.plot(rsi.index, rsi.values)
    ax_rsi.axhline(70, linestyle="--")
    ax_rsi.axhline(30, linestyle="--")
    ax_rsi.set_ylim(0, 100)
    ax_rsi.set_title("RSI (14)")
    ax_rsi.grid(True)

    fig.tight_layout()

    buffer = BytesIO()
    fig.savefig(buffer, format="png")
    plt.close(fig)

    buffer.seek(0)
    image_bytes = buffer.getvalue()

    _cache.update(
        image_bytes=image_bytes,
        rsi_value=last_rsi,
        status=status,
        ts=now,
    )

    return image_bytes, last_rsi, status

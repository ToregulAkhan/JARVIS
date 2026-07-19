"""
Central asset registry — single source of truth for all supported markets.

Adding a new asset requires ONLY a new entry in ASSETS (and optionally
a category button if it's a new category). No other code changes needed.
"""

from __future__ import annotations

from typing import TypedDict


class AssetKeywords(TypedDict):
    strong: list[str]
    weak: list[str]


class AssetConfig(TypedDict):
    name: str
    category: str
    emoji: str
    yfinance: str
    keywords: AssetKeywords
    aliases: list[str]


class CategoryConfig(TypedDict):
    name: str
    emoji: str
    button: str


# ---------------------------------------------------------------------------
# Categories (main menu)
# ---------------------------------------------------------------------------

CATEGORIES: dict[str, CategoryConfig] = {
    "gold": {"name": "Gold", "emoji": "🥇", "button": "🥇 Gold"},
    "forex": {"name": "Forex", "emoji": "💱", "button": "💱 Forex"},
    "indices": {"name": "Indices", "emoji": "📈", "button": "📈 Indices"},
    "crypto": {"name": "Cryptocurrency", "emoji": "₿", "button": "₿ Cryptocurrency"},
    "oil": {"name": "Oil", "emoji": "🛢", "button": "🛢 Oil"},
}

# Shared macro keywords — relevant across many asset classes
_MACRO_STRONG = [
    "fed", "fomc", "powell", "interest rate", "rate cut", "rate hike",
    "federal reserve", "inflation", "cpi", "ppi", "core cpi", "pce",
    "nfp", "nonfarm", "payroll", "unemployment", "jobless", "gdp",
    "retail sales", "ecb", "boj", "boe", "snb",
]
_MACRO_WEAK = [
    "usd", "dollar", "bond", "yield", "treasury",
    "trump", "biden", "sanctions", "war", "geopolit",
]

# ---------------------------------------------------------------------------
# Assets
# ---------------------------------------------------------------------------

ASSETS: dict[str, AssetConfig] = {
    # --- Gold ---
    "XAUUSD": {
        "name": "Gold",
        "category": "gold",
        "emoji": "🥇",
        "yfinance": "GC=F",
        "aliases": ["XAU", "GOLD", "GC", "GC=F", "XAU/USD", "SPOT GOLD", "BULLION"],
        "keywords": {
            "strong": [
                "gold", "xau", "xauusd", "bullion", "precious metal",
                "gold futures", "spot gold",
                *_MACRO_STRONG,
                "dxy", "treasury yield", "10-year", "safe haven",
            ],
            "weak": [
                *_MACRO_WEAK,
                "iran", "israel", "russia", "ukraine", "china", "taiwan",
                "missile", "attack", "military", "hormuz", "blockade",
            ],
        },
    },
    "XAGUSD": {
        "name": "Silver",
        "category": "gold",
        "emoji": "🥈",
        "yfinance": "SI=F",
        "aliases": ["XAG", "SILVER", "SI", "SI=F", "XAG/USD"],
        "keywords": {
            "strong": [
                "silver", "xag", "xagusd", "precious metal", "bullion",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK],
        },
    },
    # --- Forex ---
    "EURUSD": {
        "name": "EUR/USD",
        "category": "forex",
        "emoji": "💶",
        "yfinance": "EURUSD=X",
        "aliases": ["EUR/USD", "EUR-USD", "EURO"],
        "keywords": {
            "strong": [
                "eurusd", "eur/usd", "euro", "eurozone", "ecb", "lagarde",
                "german", "germany", "france", "italy", "eu economy",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "forex", "fx", "currency"],
        },
    },
    "GBPUSD": {
        "name": "GBP/USD",
        "category": "forex",
        "emoji": "💷",
        "yfinance": "GBPUSD=X",
        "aliases": ["GBP/USD", "GBP-USD", "CABLE", "STERLING", "POUND"],
        "keywords": {
            "strong": [
                "gbpusd", "gbp/usd", "pound", "sterling", "cable", "boe",
                "bank of england", "uk economy", "britain", "brexit",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "forex", "fx"],
        },
    },
    "USDJPY": {
        "name": "USD/JPY",
        "category": "forex",
        "emoji": "💴",
        "yfinance": "USDJPY=X",
        "aliases": ["USD/JPY", "USD-JPY", "YEN"],
        "keywords": {
            "strong": [
                "usdjpy", "usd/jpy", "yen", "japanese yen", "boj",
                "bank of japan", "japan economy", "tokyo", "carry trade",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "forex", "fx"],
        },
    },
    "USDCHF": {
        "name": "USD/CHF",
        "category": "forex",
        "emoji": "🇨🇭",
        "yfinance": "USDCHF=X",
        "aliases": ["USD/CHF", "USD-CHF", "SWISS FRANC", "FRANC"],
        "keywords": {
            "strong": [
                "usdchf", "usd/chf", "swiss franc", "franc", "snb",
                "swiss national bank", "switzerland", "safe haven",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "forex", "fx"],
        },
    },
    "AUDUSD": {
        "name": "AUD/USD",
        "category": "forex",
        "emoji": "🇦🇺",
        "yfinance": "AUDUSD=X",
        "aliases": ["AUD/USD", "AUD-USD", "AUSSIE", "AUSTRALIAN DOLLAR"],
        "keywords": {
            "strong": [
                "audusd", "aud/usd", "aussie", "australian dollar", "rba",
                "reserve bank of australia", "australia economy", "iron ore",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "forex", "fx", "china"],
        },
    },
    "USDCAD": {
        "name": "USD/CAD",
        "category": "forex",
        "emoji": "🇨🇦",
        "yfinance": "USDCAD=X",
        "aliases": ["USD/CAD", "USD-CAD", "LOONIE", "CANADIAN DOLLAR"],
        "keywords": {
            "strong": [
                "usdcad", "usd/cad", "loonie", "canadian dollar", "boc",
                "bank of canada", "canada economy", "oil canada",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "forex", "fx", "oil", "crude"],
        },
    },
    "NZDUSD": {
        "name": "NZD/USD",
        "category": "forex",
        "emoji": "🇳🇿",
        "yfinance": "NZDUSD=X",
        "aliases": ["NZD/USD", "NZD-USD", "KIWI", "NEW ZEALAND DOLLAR"],
        "keywords": {
            "strong": [
                "nzdusd", "nzd/usd", "kiwi", "new zealand dollar", "rbnz",
                "new zealand economy", "dairy",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "forex", "fx"],
        },
    },
    # --- Indices ---
    "SPX500": {
        "name": "S&P 500",
        "category": "indices",
        "emoji": "📈",
        "yfinance": "^GSPC",
        "aliases": ["SP500", "SPX", "S&P500", "S&P 500", "GSPC"],
        "keywords": {
            "strong": [
                "s&p 500", "s&p500", "sp500", "spx", "standard & poor",
                "wall street", "us stocks", "stock market", "equities",
                "earnings", "s&p",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "shares", "stocks", "rally", "selloff"],
        },
    },
    "NASDAQ": {
        "name": "NASDAQ",
        "category": "indices",
        "emoji": "💻",
        "yfinance": "^IXIC",
        "aliases": ["NDX", "IXIC", "NAS100", "NASDAQ100", "NASDAQ 100"],
        "keywords": {
            "strong": [
                "nasdaq", "nasdaq 100", "nas100", "tech stocks", "technology",
                "apple", "microsoft", "nvidia", "meta", "google", "amazon",
                "us stocks", "wall street",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "shares", "stocks", "chip", "semiconductor"],
        },
    },
    "DOW": {
        "name": "Dow Jones",
        "category": "indices",
        "emoji": "🏛",
        "yfinance": "^DJI",
        "aliases": ["DJIA", "DJI", "DOW JONES", "DOW30", "DOW JONES INDUSTRIAL"],
        "keywords": {
            "strong": [
                "dow jones", "dow 30", "djia", "dow", "industrial average",
                "blue chip", "wall street", "us stocks",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "shares", "stocks"],
        },
    },
    "DAX": {
        "name": "DAX",
        "category": "indices",
        "emoji": "🇩🇪",
        "yfinance": "^GDAXI",
        "aliases": ["GDAXI", "DAX40", "DAX 40", "GER40"],
        "keywords": {
            "strong": [
                "dax", "dax 40", "german stocks", "frankfurt", "germany stocks",
                "european stocks", "eurozone equities", "ecb",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "europe", "shares"],
        },
    },
    "NIKKEI": {
        "name": "Nikkei",
        "category": "indices",
        "emoji": "🇯🇵",
        "yfinance": "^N225",
        "aliases": ["N225", "NIKKEI225", "NIKKEI 225", "JP225"],
        "keywords": {
            "strong": [
                "nikkei", "nikkei 225", "n225", "japanese stocks", "tokyo stocks",
                "japan stocks", "boj", "asia stocks",
                *_MACRO_STRONG,
            ],
            "weak": [*_MACRO_WEAK, "asia", "shares"],
        },
    },
    # --- Crypto ---
    "BTCUSD": {
        "name": "Bitcoin",
        "category": "crypto",
        "emoji": "₿",
        "yfinance": "BTC-USD",
        "aliases": ["BTC", "BTC-USD", "BTC/USD", "BITCOIN", "XBT"],
        "keywords": {
            "strong": [
                "bitcoin", "btc", "btcusd", "btc/usd", "crypto", "cryptocurrency",
                "blockchain", "halving", "satoshi", "digital gold",
                "etf bitcoin", "spot bitcoin etf",
            ],
            "weak": [*_MACRO_WEAK, "token", "web3", "defi"],
        },
    },
    "ETHUSD": {
        "name": "Ethereum",
        "category": "crypto",
        "emoji": "Ξ",
        "yfinance": "ETH-USD",
        "aliases": ["ETH", "ETH-USD", "ETH/USD", "ETHEREUM"],
        "keywords": {
            "strong": [
                "ethereum", "eth", "ethusd", "eth/usd", "ether", "vitalik",
                "smart contract", "defi", "layer 2", "staking",
            ],
            "weak": ["crypto", "cryptocurrency", "token", "web3", "blockchain"],
        },
    },
    "SOLUSD": {
        "name": "Solana",
        "category": "crypto",
        "emoji": "◎",
        "yfinance": "SOL-USD",
        "aliases": ["SOL", "SOL-USD", "SOL/USD", "SOLANA"],
        "keywords": {
            "strong": ["solana", "sol", "solusd", "sol/usd"],
            "weak": ["crypto", "cryptocurrency", "defi", "blockchain", "web3"],
        },
    },
    "BNBUSD": {
        "name": "BNB",
        "category": "crypto",
        "emoji": "🔶",
        "yfinance": "BNB-USD",
        "aliases": ["BNB", "BNB-USD", "BNB/USD", "BINANCE COIN"],
        "keywords": {
            "strong": ["bnb", "binance coin", "binance", "bnbusd"],
            "weak": ["crypto", "cryptocurrency", "exchange", "token"],
        },
    },
    "XRPUSD": {
        "name": "XRP",
        "category": "crypto",
        "emoji": "💧",
        "yfinance": "XRP-USD",
        "aliases": ["XRP", "XRP-USD", "XRP/USD", "RIPPLE"],
        "keywords": {
            "strong": ["xrp", "ripple", "xrpusd", "xrp/usd", "sec ripple"],
            "weak": ["crypto", "cryptocurrency", "token", "payment"],
        },
    },
    # --- Oil ---
    "BRENT": {
        "name": "Brent",
        "category": "oil",
        "emoji": "🛢",
        "yfinance": "BZ=F",
        "aliases": ["BRENT CRUDE", "BZ=F", "UKOIL", "BRENT OIL"],
        "keywords": {
            "strong": [
                "brent", "brent crude", "north sea", "opec", "opec+",
                "oil price", "crude oil", "petroleum", "barrel",
                "saudi", "hormuz", "supply cut", "production cut",
            ],
            "weak": [
                "oil", "energy", "refinery", "gasoline", "diesel",
                "iron", "israel", "russia", "ukraine", "war", "sanctions",
            ],
        },
    },
    "WTI": {
        "name": "WTI",
        "category": "oil",
        "emoji": "🛢",
        "yfinance": "CL=F",
        "aliases": ["WTI CRUDE", "CL=F", "USOIL", "WEST TEXAS", "CRUDE OIL"],
        "keywords": {
            "strong": [
                "wti", "west texas", "crude oil", "oil price", "opec", "opec+",
                "petroleum", "barrel", "us oil", "shale", "eia inventory",
                "supply cut", "production cut",
            ],
            "weak": [
                "oil", "energy", "refinery", "gasoline", "diesel",
                "iron", "israel", "hormuz", "sanctions",
            ],
        },
    },
}

# ---------------------------------------------------------------------------
# UI labels (dashboard buttons — same for every asset)
# ---------------------------------------------------------------------------

BTN_BACK = "⬅️ Back"
BTN_SETTINGS = "⚙ Settings"
BTN_LATEST_SIGNAL = "📊 Latest Signal"
BTN_LATEST_NEWS = "📰 Latest News"
BTN_AI_ANALYSIS = "🤖 AI Analysis"
BTN_RSI = "📈 RSI"
BTN_TECHNICAL = "📉 Technical Analysis"
BTN_SIGNAL_HISTORY = "📜 Signal History"
BTN_REFRESH = "🔄 Refresh"
BTN_ACCURACY = "📈 Accuracy"
BTN_MORNING_BRIEFING = "🧠 Morning Briefing"
BTN_PORTFOLIO = "📊 Portfolio"
BTN_OPEN_TRADE = "➕ Open Trade"
BTN_CLOSE_TRADE = "✅ Close Trade"
BTN_TRADE_HISTORY = "📜 Trade History"
BTN_ECONOMIC_CALENDAR = "📅 Economic Calendar"
BTN_JARVIS_HOME = "🤖 JARVIS"

DASHBOARD_BUTTONS = [
    BTN_LATEST_SIGNAL,
    BTN_LATEST_NEWS,
    BTN_AI_ANALYSIS,
    BTN_RSI,
    BTN_TECHNICAL,
    BTN_SIGNAL_HISTORY,
    BTN_REFRESH,
    BTN_ACCURACY,
    BTN_MORNING_BRIEFING,
    BTN_PORTFOLIO,
    BTN_OPEN_TRADE,
    BTN_CLOSE_TRADE,
    BTN_BACK,
]

# Reverse lookup: compact alias → canonical ticker
_ALIAS_MAP: dict[str, str] = {}


def _build_alias_map() -> None:
    if _ALIAS_MAP:
        return
    for ticker, cfg in ASSETS.items():
        _ALIAS_MAP[ticker.upper()] = ticker
        _ALIAS_MAP[ticker.upper().replace("/", "").replace("-", "")] = ticker
        for alias in cfg["aliases"]:
            key = alias.upper().replace("/", "").replace("-", "").replace(" ", "")
            _ALIAS_MAP[key] = ticker
            _ALIAS_MAP[alias.upper()] = ticker


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_asset(ticker: str) -> AssetConfig | None:
    """Return asset config by canonical or alias ticker."""
    _build_alias_map()
    canonical = normalize_ticker(ticker)
    return ASSETS.get(canonical)


def normalize_ticker(raw: str) -> str:
    """Map any alias to the canonical ticker key in ASSETS."""
    _build_alias_map()
    if not raw:
        return ""
    compact = raw.strip().upper().replace("/", "").replace("-", "").replace(" ", "")
    if compact in _ALIAS_MAP:
        return _ALIAS_MAP[compact]
    upper = raw.strip().upper()
    if upper in ASSETS:
        return upper
    return compact


def get_assets_by_category(category: str) -> list[tuple[str, AssetConfig]]:
    """Return [(ticker, config), ...] for a category, sorted by name."""
    items = [(t, cfg) for t, cfg in ASSETS.items() if cfg["category"] == category]
    return sorted(items, key=lambda x: x[1]["name"])


def get_category(category_id: str) -> CategoryConfig | None:
    return CATEGORIES.get(category_id)


def category_from_button(label: str) -> str | None:
    """Resolve a main-menu button label to a category id."""
    for cat_id, cfg in CATEGORIES.items():
        if cfg["button"] == label:
            return cat_id
    return None


def asset_from_button(label: str, category: str | None = None) -> str | None:
    """Resolve an asset button label (e.g. '• XAUUSD') to canonical ticker."""
    cleaned = label.lstrip("• ").strip().upper()
    ticker = normalize_ticker(cleaned)
    if ticker not in ASSETS:
        return None
    if category and ASSETS[ticker]["category"] != category:
        return None
    return ticker


def is_relevant_to_asset(title: str, asset: str) -> bool:
    """
    Keyword filter for a specific asset.
    Strong keyword → relevant immediately.
    Weak keywords → need at least 2 matches (reduces noise).
    """
    cfg = get_asset(asset)
    if not cfg:
        return False

    text = (title or "").lower()
    keywords = cfg["keywords"]

    if any(kw in text for kw in keywords["strong"]):
        return True

    weak_hits = sum(1 for kw in keywords["weak"] if kw in text)
    return weak_hits >= 2


def get_asset_button_label(ticker: str) -> str:
    """Button label shown in category submenu."""
    return f"• {ticker}"


def get_news_emoji_for_title(title: str) -> str:
    """Pick the best-matching asset emoji for a news headline."""
    text = (title or "").lower()
    for ticker, cfg in ASSETS.items():
        strong = cfg["keywords"]["strong"]
        if any(kw in text for kw in strong[:5]):  # check primary keywords first
            return cfg["emoji"]
    return "📰"


def all_tickers() -> list[str]:
    return list(ASSETS.keys())
"""Publisher tiers derived from exact DNS suffixes, never headline claims."""
from urllib.parse import urlsplit

TIERS = {"tier1": ("federalreserve.gov", "bls.gov", "treasury.gov", "ecb.europa.eu"),
         "tier2": ("reuters.com", "bloomberg.com", "wsj.com", "ft.com")}


def source_tier(link, source=""):
    try:
        host = (urlsplit(link or "").hostname or "").lower().rstrip(".")
    except ValueError:
        host = ""
    for tier, domains in TIERS.items():
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return tier
    return "tier3"

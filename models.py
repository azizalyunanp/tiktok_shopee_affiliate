from __future__ import annotations

from dataclasses import dataclass, field


class BotAffiliateError(Exception):
    """Base exception for bot affiliate."""


class ScrapeError(BotAffiliateError):
    """Raised when scraping fails."""


class GenerationError(BotAffiliateError):
    """Raised when Claude/LLM generation or schema retry fails."""


class ValidationError(BotAffiliateError):
    """Raised when validation fails."""


@dataclass
class ProductData:
    source: str
    name: str
    url: str | None = None
    shop_id: str | None = None
    item_id: str | None = None
    price: int | None = None
    price_before: int | None = None
    sold: int | None = None
    rating: float | None = None
    rating_count: int | None = None
    description: str | None = None
    shop_name: str | None = None
    image_urls: list[str] = field(default_factory=list)

"""Compatibility wrapper for the shared read-only event query."""
from services.queries import search_events


def search_event_allcpp(keyword: str, city: str = "", page: int = 1, size: int = 20) -> list:
    """Return an empty list only if the search succeeded with zero matches."""
    return search_events(None, keyword, city, page, size)

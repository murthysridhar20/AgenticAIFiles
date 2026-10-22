"""Retriever protocol and Evidence model.

This is the seam for swapping retrievers: the keyword stub ships first, and an
embedding-based retriever can replace it later without touching any pipeline code.
Contract: ``retrieve(query, k) -> list[Evidence]`` (docs/schemas.md section 8).
"""

from typing import Protocol, runtime_checkable

from orchestrai.schemas import Evidence

__all__ = ["Evidence", "Retriever"]


@runtime_checkable
class Retriever(Protocol):
    """Finds policy passages relevant to a query."""

    method: str

    def retrieve(self, query: str, k: int) -> list[Evidence]:
        """Return up to ``k`` passages, most relevant first. An empty list is a valid answer."""
        ...

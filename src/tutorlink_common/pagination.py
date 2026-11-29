"""Pagination: ``?page=1&page_size=20`` in, ``{items, total, page, page_size}`` out."""

from collections.abc import Sequence

from fastapi import Query
from pydantic import BaseModel

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class PageParams:
    """FastAPI dependency: ``params: PageParams = Depends()``."""

    def __init__(
        self,
        page: int = Query(1, ge=1, description="Številka strani (od 1 naprej)."),
        page_size: int = Query(
            DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="Število elementov na stran."
        ),
    ) -> None:
        self.page = page
        self.page_size = page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        return self.page_size


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int

    @classmethod
    def create(cls, items: Sequence[T], total: int, params: PageParams) -> "Page[T]":
        return cls(items=list(items), total=total, page=params.page, page_size=params.page_size)

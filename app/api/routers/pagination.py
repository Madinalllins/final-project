from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query

MAX_LIMIT = 100
DEFAULT_LIMIT = 20


@dataclass(frozen=True, slots=True)
class PageParams:
    limit: int
    offset: int


async def page_params(
    limit: Annotated[
        int,
        Query(
            ge=1,
            description="Размер страницы. Значения больше максимума приводятся к максимуму.",
        ),
    ] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0, description="Сколько записей пропустить.")] = 0,
) -> PageParams:
    # Контракт: limit больше максимума не ошибка, а приводится к 100.
    return PageParams(limit=min(limit, MAX_LIMIT), offset=offset)


Paging = Annotated[PageParams, Depends(page_params)]

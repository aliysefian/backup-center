from __future__ import annotations

from math import ceil
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from ..core.config import get_settings


def paginate(s: Session, q: Select[Any], page: int, page_size: int) -> tuple[list[Any], int]:
    total = s.scalar(select(func.count()).select_from(q.order_by(None).subquery())) or 0
    rows = s.scalars(q.limit(page_size).offset((page - 1) * page_size)).all()
    return list(rows), int(total)


def pages(total: int, size: int) -> int:
    return ceil(total / size) if size else 0


def st():  # noqa: ANN201
    return get_settings()

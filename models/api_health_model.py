"""How the API is doing: requests counted per route, and the errors themselves.

Written once a minute by controllers.helpers.api_health and kept for
HISTORY_DAYS. Neither says who made the request.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class ApiStatModel(Base):
    """One route's requests in one stretch of ten minutes."""

    __tablename__ = "api_stats"

    starts_at: Mapped[datetime] = mapped_column(DateTime, primary_key=True)
    method: Mapped[str] = mapped_column(String(10), primary_key=True)
    # As declared, "/admin/users/{user_id}", so it holds no ids.
    route: Mapped[str] = mapped_column(String(160), primary_key=True)
    requests: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="The server's fault")
    refused: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="Turned down: not signed in, not found, not valid"
    )
    slow: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="Took over a second")
    total_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    max_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ApiErrorModel(Base):
    """One request that failed through a fault of the server's."""

    __tablename__ = "api_errors"
    __table_args__ = (Index("idx_api_errors_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, name="api_error_id")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    route: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False)
    # With emails, phone numbers and query values taken out.
    message: Mapped[str] = mapped_column(String(300), nullable=True)

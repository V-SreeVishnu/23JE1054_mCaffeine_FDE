"""Database schema.

Design notes (each is a decision you may be asked to defend):
- Money is stored as integer paise (BigInteger). Floats cannot represent
  0.1 exactly, so 0.1 + 0.2 != 0.3; integers make sums exact.
- Dates are SQL DATE (ISO yyyy-mm-dd); formatting to dd-mm-yyyy is the UI's job.
- Roles are two booleans, not a single enum, because lead1 is both Creator
  and Approver. Authorization code asks "can this user approve?" not
  "is this user an approver-type?".
- po_number has a UNIQUE constraint in the database itself. That is what stops
  duplicates, even if two uploads race; the app only translates the error into
  a friendly message. NULL is allowed (an unreadable PDF starts with no number),
  and SQL treats NULLs as distinct, so many blank drafts can coexist.
- po_events is append-only history. The API has no update/delete route for it,
  and on Postgres a trigger (see init_db.py) rejects UPDATE/DELETE as well.
"""
import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class POStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class POAction(str, enum.Enum):
    CREATED = "CREATED"
    EDITED = "EDITED"
    SUBMITTED = "SUBMITTED"
    RESUBMITTED = "RESUBMITTED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(128), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_creator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_approver: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    @property
    def roles(self) -> list[str]:
        r = []
        if self.is_creator:
            r.append("CREATOR")
        if self.is_approver:
            r.append("APPROVER")
        return r


class AuthSession(Base):
    """Server-side login sessions.

    The browser only holds a random token in an HttpOnly cookie; we store its
    SHA-256 hash. Because the session lives in the DB, logout (or disabling a
    user) takes effect immediately, unlike a self-contained JWT.
    """

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    user: Mapped[User] = relationship()


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_number: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True
    )  # constraint name: purchase_orders_po_number_key on Postgres
    po_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    vendor_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    document_total_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    status: Mapped[POStatus] = mapped_column(
        Enum(POStatus, name="po_status", native_enum=False, length=16),
        nullable=False,
        default=POStatus.DRAFT,
        index=True,
    )
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)

    # Extraction metadata (Part 1)
    extraction_method: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    extraction_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Original PDF in object storage (never on the server's disk in production)
    pdf_object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    pdf_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pdf_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pdf_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Latest decision, denormalised for the list view. The full record is po_events.
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    created_by: Mapped[User] = relationship(foreign_keys=[created_by_id])
    decided_by: Mapped[User | None] = relationship(foreign_keys=[decided_by_id])
    line_items: Mapped[list["LineItem"]] = relationship(
        back_populates="po", cascade="all, delete-orphan", order_by="LineItem.line_no"
    )
    events: Mapped[list["POEvent"]] = relationship(
        back_populates="po", order_by="POEvent.id"
    )


class LineItem(Base):
    __tablename__ = "po_line_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    sku: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Numeric, not float: quantities can be fractional (kg of raw material)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    unit_price_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    line_total_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    po: Mapped[PurchaseOrder] = relationship(back_populates="line_items")


class POEvent(Base):
    """Append-only action history: who did what, when (server clock), and why."""

    __tablename__ = "po_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), nullable=False, index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    action: Mapped[POAction] = mapped_column(
        Enum(POAction, name="po_action", native_enum=False, length=16), nullable=False
    )
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_status: Mapped[str] = mapped_column(String(16), nullable=False)
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set by the database, not the client, so nobody can backdate an entry.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    po: Mapped[PurchaseOrder] = relationship(back_populates="events")
    actor: Mapped[User] = relationship()

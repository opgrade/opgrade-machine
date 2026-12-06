"""Local database schema (SQLite). Every table carries a UUID for future PostgreSQL sync."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.types import TypeDecorator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetimes. SQLite drops the timezone: without this, dates read back are
    naive, serialised without offset, and shown hours off (local time) in the interface."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value


class Base(DeclarativeBase):
    pass


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(50))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    # Loi 25: current consent state. The full history is in consent_records.
    consent_service_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    consent_policy_version: Mapped[str | None] = mapped_column(String(30))
    consent_marketing: Mapped[bool | None] = mapped_column(Boolean, default=False)
    anonymized_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    cards: Mapped[list["Card"]] = relationship(back_populates="client")
    orders: Mapped[list["Order"]] = relationship(back_populates="client")


class ConsentRecord(Base):
    """Append-only register of consent decisions and privacy requests (Loi 25).

    Holds no personal data itself, so it survives anonymization as proof of what was done.
    """

    __tablename__ = "consent_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"))
    kind: Mapped[str] = mapped_column(String(20))  # service | marketing | access | anonymization
    granted: Mapped[bool | None] = mapped_column(Boolean)
    policy_version: Mapped[str | None] = mapped_column(String(30))
    method: Mapped[str | None] = mapped_column(String(20))  # touch | paper | verbal | email
    recorded_by: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class Order(Base):
    """A batch of cards handed in by one client (counter, store or mail)."""

    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    number: Mapped[str | None] = mapped_column(String(30), unique=True)  # "OPG-2026-000042"
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"))
    channel: Mapped[str] = mapped_column(String(20))  # counter | store | mail
    status: Mapped[str] = mapped_column(String(20), default="received")
    notes: Mapped[str | None] = mapped_column(Text)
    tracking_in: Mapped[str | None] = mapped_column(String(100))
    tracking_out: Mapped[str | None] = mapped_column(String(100))
    return_address: Mapped[str | None] = mapped_column(Text)  # personal data: cleared on anonymization
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    graded_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    returned_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    client: Mapped[Client] = relationship(back_populates="orders")
    cards: Mapped[list["Card"]] = relationship(back_populates="order")


class CardType(Base):
    """Analysis profile for a card category (dimensions, category)."""

    __tablename__ = "card_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(50))  # tcg | sport | other
    width_mm: Mapped[float] = mapped_column(Float)
    height_mm: Mapped[float] = mapped_column(Float)
    thickness_mm: Mapped[float | None] = mapped_column(Float)
    has_border: Mapped[bool] = mapped_column(Boolean, default=True)
    # Online catalog used to identify cards of this type (see identify.CATALOGS); None = manual entry.
    catalog: Mapped[str | None] = mapped_column(String(30))
    corner_radius_mm: Mapped[float | None] = mapped_column(Float)  # None: 3.0 mm (standard die cut)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Card(Base):
    __tablename__ = "cards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    card_type_id: Mapped[int] = mapped_column(ForeignKey("card_types.id"))
    name: Mapped[str] = mapped_column(String(200))
    set_name: Mapped[str | None] = mapped_column(String(200))
    year: Mapped[int | None] = mapped_column(Integer)
    card_number: Mapped[str | None] = mapped_column(String(50))
    language: Mapped[str | None] = mapped_column(String(20))
    rarity: Mapped[str | None] = mapped_column(String(100))
    # Catalog reference when the card was identified online (None = typed by the operator).
    external_source: Mapped[str | None] = mapped_column(String(30))
    external_id: Mapped[str | None] = mapped_column(String(100))
    reference_image_url: Mapped[str | None] = mapped_column(String(500))
    # Grade of a card already graded elsewhere (PSA, BGS, CGC...): the learning reference.
    reference_company: Mapped[str | None] = mapped_column(String(20))
    reference_grade: Mapped[float | None] = mapped_column(Float)
    reference_cert: Mapped[str | None] = mapped_column(String(30))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)

    client: Mapped[Client] = relationship(back_populates="cards")
    order: Mapped["Order | None"] = relationship(back_populates="cards")
    card_type: Mapped[CardType] = relationship()
    sessions: Mapped[list["GradingSession"]] = relationship(back_populates="card")


class GradingSession(Base):
    __tablename__ = "grading_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    card_id: Mapped[int] = mapped_column(ForeignKey("cards.id"))
    machine_id: Mapped[str] = mapped_column(String(50))
    state: Mapped[str] = mapped_column(String(30))
    simulated: Mapped[bool] = mapped_column(Boolean)
    operator: Mapped[str | None] = mapped_column(String(100))
    rules_version: Mapped[str] = mapped_column(String(50))
    model_version: Mapped[str | None] = mapped_column(String(50))
    final_grade: Mapped[int | None] = mapped_column(Integer)
    # Public, random certificate number ("OPG-7KQ2-M9XD"), assigned when grading completes.
    certificate_number: Mapped[str | None] = mapped_column(String(20), unique=True)
    calibration_id: Mapped[int | None] = mapped_column(ForeignKey("calibrations.id"))
    confidence: Mapped[float | None] = mapped_column(Float)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=True)
    # Operator's choice: test session (hand-held camera, trial...) kept out of the learning data.
    training_excluded: Mapped[bool | None] = mapped_column(Boolean, default=False)
    explanation: Mapped[list | None] = mapped_column(JSON)
    last_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now, onupdate=_now)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    card: Mapped[Card] = relationship(back_populates="sessions")
    captures: Mapped[list["Capture"]] = relationship(back_populates="session", cascade="all, delete-orphan")
    measurements: Mapped[list["Measurement"]] = relationship(cascade="all, delete-orphan")
    subgrades: Mapped[list["Subgrade"]] = relationship(cascade="all, delete-orphan")
    defects: Mapped[list["Defect"]] = relationship(cascade="all, delete-orphan")


class Capture(Base):
    __tablename__ = "captures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    session_id: Mapped[int] = mapped_column(ForeignKey("grading_sessions.id"))
    side: Mapped[str] = mapped_column(String(10))
    lighting: Mapped[str] = mapped_column(String(30))
    raw_path: Mapped[str] = mapped_column(String(500))
    warped_path: Mapped[str] = mapped_column(String(500))
    width_px: Mapped[int] = mapped_column(Integer)
    height_px: Mapped[int] = mapped_column(Integer)
    sharpness: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)

    session: Mapped[GradingSession] = relationship(back_populates="captures")


class Measurement(Base):
    __tablename__ = "measurements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("grading_sessions.id"))
    side: Mapped[str | None] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(50))
    value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(20))


class Subgrade(Base):
    __tablename__ = "subgrades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("grading_sessions.id"))
    criterion: Mapped[str] = mapped_column(String(30))
    value: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(20))  # auto | operator | model
    confidence: Mapped[float | None] = mapped_column(Float)
    details: Mapped[dict | None] = mapped_column(JSON)


class User(Base):
    """Machine account. Roles: operator (grading, clients, orders) and admin (everything)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    username: Mapped[str] = mapped_column(String(30), unique=True)
    display_name: Mapped[str | None] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))  # operator | admin
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class AuthSession(Base):
    """Login session. Only a SHA-256 of the cookie token is stored."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    ip: Mapped[str | None] = mapped_column(String(64))

    user: Mapped[User] = relationship()


class AuditEvent(Base):
    """Security journal: logins, account changes, sensitive actions. No personal client data."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    username: Mapped[str | None] = mapped_column(String(30))
    action: Mapped[str] = mapped_column(String(40))
    target: Mapped[str | None] = mapped_column(String(100))  # e.g. "client:12", "user:3"
    details: Mapped[dict | None] = mapped_column(JSON)
    ip: Mapped[str | None] = mapped_column(String(64))


class Calibration(Base):
    """Camera calibration (lens, tray scale, colour). One is active; every grading records which."""

    __tablename__ = "calibrations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    created_by: Mapped[str | None] = mapped_column(String(30))
    machine_id: Mapped[str] = mapped_column(String(50))
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    board: Mapped[dict] = mapped_column(JSON)  # BoardSpec, with the MEASURED square size
    image_width: Mapped[int] = mapped_column(Integer)
    image_height: Mapped[int] = mapped_column(Integer)
    camera_matrix: Mapped[list] = mapped_column(JSON)
    dist_coeffs: Mapped[list] = mapped_column(JSON)
    rms_px: Mapped[float] = mapped_column(Float)
    views: Mapped[int] = mapped_column(Integer)
    px_per_mm: Mapped[float] = mapped_column(Float)
    scale_variation: Mapped[float] = mapped_column(Float)
    colour_gains: Mapped[list | None] = mapped_column(JSON)  # B, G, R multipliers
    uniformity: Mapped[float | None] = mapped_column(Float)
    warnings: Mapped[list | None] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text)


class Defect(Base):
    """Defect found by the machine on one face (surface relief for now), in mm on the face."""

    __tablename__ = "defects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("grading_sessions.id"))
    side: Mapped[str] = mapped_column(String(10))
    criterion: Mapped[str] = mapped_column(String(30))  # surface (corners/edges later)
    kind: Mapped[str] = mapped_column(String(30))  # scratch | mark
    x_mm: Mapped[float] = mapped_column(Float)
    y_mm: Mapped[float] = mapped_column(Float)
    w_mm: Mapped[float] = mapped_column(Float)
    h_mm: Mapped[float] = mapped_column(Float)
    length_mm: Mapped[float] = mapped_column(Float)
    area_mm2: Mapped[float] = mapped_column(Float)
    contrast: Mapped[float] = mapped_column(Float)
    severity: Mapped[str] = mapped_column(String(20))  # minor | moderate | major
    lighting: Mapped[str | None] = mapped_column(String(30))
    location: Mapped[str | None] = mapped_column(String(20))  # corner (tl, tr, br, bl) or edge (top, ...)
    source: Mapped[str] = mapped_column(String(20), default="auto")

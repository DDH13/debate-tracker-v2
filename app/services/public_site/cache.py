"""The public pages' cache for expensive shared data (tournament snapshots, field means,
category figures, school aggregates, the overview), in two layers.

1. An in-process TTL dict (`public_cache_ttl_seconds`). Workers don't share it, so the TTL
   bounds how stale a write made through another worker can look.
2. For `persisted()`, a row in `public_snapshot` (`app/models/public_snapshot.py`). On a
   serverless host instances come and go, so the first layer is usually empty and every cold
   instance used to rebuild these values from full-table queries; the row lets one build serve
   them all.

Values must be plain data (dataclasses, pydantic models, enums, dicts, numbers), never ORM
objects: they outlive the request's session. `invalidate()` empties both layers; the middleware
in `app/main.py` calls it after any successful data write, and the import runner after an
import lands. Rows also expire after `public_snapshot_ttl_seconds`, for writes that bypass both.

Rows are stored as JSON through `encode` / `decode`, never pickle: decoding only ever
constructs dataclasses, pydantic models and enums defined under `app.`."""

import dataclasses
import importlib
import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, TypeVar

from pydantic import BaseModel
from sqlalchemy import Engine, delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from app.core.config import settings
from app.models.public_snapshot import PublicSnapshot

T = TypeVar("T")
logger = logging.getLogger(__name__)

_lock = threading.Lock()
_store: dict[object, tuple[float, object]] = {}


def _get_local(key: object) -> tuple[bool, object]:
    with _lock:
        hit = _store.get(key)
        if hit is not None and hit[0] > time.monotonic():
            return True, hit[1]
    return False, None


def _put_local(key: object, value: object) -> None:
    with _lock:
        _store[key] = (time.monotonic() + settings.public_cache_ttl_seconds, value)


def cached(key: object, build: Callable[[], T]) -> T:
    """In-process only: for values that are cheap to rebuild or vary too much to persist."""
    if settings.public_cache_ttl_seconds <= 0:
        return build()
    found, value = _get_local(key)
    if found:
        return value  # type: ignore[return-value]
    value = build()
    _put_local(key, value)
    return value


def persisted(session: Session, key: str | tuple[Any, ...], build: Callable[[], T]) -> T:
    """Like `cached`, with a `public_snapshot` row behind the in-process layer. Any trouble
    with the row (no table yet, a value that won't encode) falls back to `build()`: the
    snapshot is an optimisation, never the source of truth."""
    if settings.public_cache_ttl_seconds <= 0:
        return build()
    found, value = _get_local(key)
    if found:
        return value  # type: ignore[return-value]
    if not _persistence_on():
        value = build()
        _put_local(key, value)
        return value

    bind = session.get_bind()
    row_key = json.dumps(key if isinstance(key, str) else list(key), separators=(",", ":"))
    stored = _read(bind, row_key)
    if stored is not None:
        try:
            value = decode(stored)
        except Exception:  # an old or foreign encoding: rebuild and overwrite it
            logger.warning("unreadable public snapshot %s; rebuilding", row_key, exc_info=True)
        else:
            _put_local(key, value)
            return value  # type: ignore[return-value]
    value = build()
    _put_local(key, value)
    _write(bind, row_key, value)
    return value


def clear() -> None:
    """Empties the in-process layer only."""
    with _lock:
        _store.clear()


def invalidate(bind: Engine) -> None:
    """Empties both layers: call after anything that changes the data the public pages show."""
    clear()
    if not _persistence_on():
        return  # rows are never read then, so stale ones don't matter
    try:
        _ensure_table(bind)
        with bind.begin() as conn:
            conn.execute(delete(PublicSnapshot))
    except SQLAlchemyError:
        # The TTL still bounds how long a stale row can live.
        logger.warning("could not clear public snapshots", exc_info=True)


# --- the persisted layer ----------------------------------------------------------------------


def _persistence_on() -> bool:
    return settings.public_cache_ttl_seconds > 0 and settings.public_snapshot_ttl_seconds > 0

_ready: set[int] = set()


def _ensure_table(bind: Engine) -> None:
    """Creates `public_snapshot` if it is missing. Production runs with INIT_DB_ON_STARTUP off,
    so `create_all` never adds a new table there; this one is disposable, so it may create
    itself on first use (once per engine and process)."""
    if id(bind) not in _ready:
        PublicSnapshot.__table__.create(bind, checkfirst=True)  # type: ignore[attr-defined]
        _ready.add(id(bind))


def _read(bind: Engine, row_key: str) -> str | None:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=settings.public_snapshot_ttl_seconds)
    try:
        _ensure_table(bind)
        with bind.connect() as conn:
            row = conn.execute(
                select(PublicSnapshot.data, PublicSnapshot.computed_at).where(PublicSnapshot.key == row_key)
            ).first()
    except SQLAlchemyError:
        logger.warning("could not read public snapshot %s", row_key, exc_info=True)
        return None
    if row is None:
        return None
    computed_at = row.computed_at
    if computed_at.tzinfo is None:  # SQLite hands back naive datetimes
        computed_at = computed_at.replace(tzinfo=timezone.utc)
    return row.data if computed_at >= cutoff else None


def _write(bind: Engine, row_key: str, value: object) -> None:
    try:
        data = encode(value)
    except TypeError:
        logger.warning("public snapshot %s does not encode; not persisted", row_key, exc_info=True)
        return
    try:
        with bind.begin() as conn:
            # Delete-then-insert rather than a dialect-specific upsert; two instances building
            # the same key at once just write it twice.
            conn.execute(delete(PublicSnapshot).where(PublicSnapshot.key == row_key))
            conn.execute(
                PublicSnapshot.__table__.insert().values(  # type: ignore[attr-defined]
                    key=row_key, data=data, computed_at=datetime.now(timezone.utc)
                )
            )
    except SQLAlchemyError:
        logger.warning("could not write public snapshot %s", row_key, exc_info=True)


# --- JSON codec -------------------------------------------------------------------------------
# Tags are dicts keyed "__x"; a plain dict whose keys aren't all strings, or that has a key
# starting with "__", is stored as a list of pairs so it can't be mistaken for one.


def _class_name(cls: type) -> str:
    return f"{cls.__module__}:{cls.__qualname__}"


def _resolve(name: str) -> type:
    module_name, _, qualname = name.partition(":")
    if not module_name.startswith("app."):
        raise ValueError(f"refusing to decode {name!r}")
    obj: Any = importlib.import_module(module_name)
    for part in qualname.split("."):
        obj = getattr(obj, part)
    if not isinstance(obj, type) or not (
        dataclasses.is_dataclass(obj) or issubclass(obj, (BaseModel, Enum))
    ):
        raise ValueError(f"refusing to decode {name!r}")
    return obj


def _enc(v: Any) -> Any:
    if isinstance(v, Enum):  # before str/int: str and int enums are instances of both
        return {"__e": _class_name(type(v)), "v": _enc(v.value)}
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, datetime):
        return {"__dt": v.isoformat()}
    if isinstance(v, date):
        return {"__date": v.isoformat()}
    if isinstance(v, Decimal):
        return {"__dec": str(v)}
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return {
            "__dc": _class_name(type(v)),
            "f": {f.name: _enc(getattr(v, f.name)) for f in dataclasses.fields(v)},
        }
    if isinstance(v, BaseModel):
        return {
            "__m": _class_name(type(v)),
            "f": {name: _enc(getattr(v, name)) for name in type(v).model_fields},
        }
    if isinstance(v, tuple):
        return {"__t": [_enc(x) for x in v]}
    if isinstance(v, (set, frozenset)):
        return {"__s": [_enc(x) for x in v]}
    if isinstance(v, list):
        return [_enc(x) for x in v]
    if isinstance(v, dict):
        if all(isinstance(k, str) and not k.startswith("__") for k in v):
            return {k: _enc(x) for k, x in v.items()}
        return {"__kv": [[_enc(k), _enc(x)] for k, x in v.items()]}
    raise TypeError(f"cannot encode {type(v).__name__}")


def _dec(v: Any) -> Any:
    if isinstance(v, list):
        return [_dec(x) for x in v]
    if not isinstance(v, dict):
        return v
    if "__e" in v:
        return _resolve(v["__e"])(_dec(v["v"]))
    if "__dt" in v:
        return datetime.fromisoformat(v["__dt"])
    if "__date" in v:
        return date.fromisoformat(v["__date"])
    if "__dec" in v:
        return Decimal(v["__dec"])
    if "__dc" in v:
        cls = _resolve(v["__dc"])
        values = {name: _dec(x) for name, x in v["f"].items()}
        init = {f.name for f in dataclasses.fields(cls) if f.init}
        obj = cls(**{k: x for k, x in values.items() if k in init})
        for k, x in values.items():
            if k not in init:
                object.__setattr__(obj, k, x)
        return obj
    if "__m" in v:
        cls = _resolve(v["__m"])
        return cls.model_construct(**{name: _dec(x) for name, x in v["f"].items()})
    if "__t" in v:
        return tuple(_dec(x) for x in v["__t"])
    if "__s" in v:
        return {_dec(x) for x in v["__s"]}
    if "__kv" in v:
        return {_dec(k): _dec(x) for k, x in v["__kv"]}
    return {k: _dec(x) for k, x in v.items()}


def encode(value: object) -> str:
    return json.dumps(_enc(value), separators=(",", ":"))


def decode(data: str) -> Any:
    return _dec(json.loads(data))

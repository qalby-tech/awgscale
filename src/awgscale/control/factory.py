"""The one service of this process, put together from its settings."""
from __future__ import annotations

from functools import lru_cache

from awgscale.core.ashell import run
from awgscale.exits.registry import DatabaseKeyValue, FileKeyValue, KeyValue, Registry

from .compile import Compiler
from .reports import Reports
from .service import ControlService
from .settings import ControlSettings, get_settings


def build_store(settings: ControlSettings) -> KeyValue:
    """The database's `meta`, the exits service's own place for the exits; a file in the tests."""
    if settings.state_file:
        return FileKeyValue(settings.state_file)
    return DatabaseKeyValue(settings.dsn, settings.db_password_file)


def build_service(settings: ControlSettings) -> ControlService:
    store = build_store(settings)
    return ControlService(settings=settings, compiler=Compiler(settings, Registry(store), run), reports=Reports(store))


@lru_cache
def get_service() -> ControlService:
    return build_service(get_settings())

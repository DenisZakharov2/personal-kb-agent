"""personal-kb-agent package."""

from collections.abc import Callable

_version_fn: Callable[[str], str] | None = None
try:
    from importlib.metadata import version as _metadata_version

    _version_fn = _metadata_version
except ImportError:  # Python без importlib.metadata (fallback для старых окружений)
    try:
        from importlib_metadata import version as _metadata_version_fallback  # type: ignore[import-not-found]

        _version_fn = _metadata_version_fallback
    except ImportError:
        _version_fn = None

try:
    if _version_fn is not None:
        __version__ = _version_fn("personal-kb-agent")
    else:
        __version__ = "0.0.0+unknown"
except Exception:  # noqa: BLE001
    __version__ = "0.0.0+unknown"

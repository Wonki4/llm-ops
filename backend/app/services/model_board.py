"""One board from the called name to the GPUs."""

from urllib.parse import urlsplit

LITELLM, DEFAULT = "litellm", "default"  # sources that are no registered cluster


def service_address(base: str | None) -> tuple[str, str] | None:
    """The service and the namespace of an address that only exists inside a cluster."""
    parts = (urlsplit(base).hostname or "").rstrip(".").split(".") if base else []
    return (parts[0], parts[1]) if parts[2:] in (["svc"], ["svc", "cluster", "local"]) else None

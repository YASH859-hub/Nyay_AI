"""Only fixed internal mock aliases may be routed. Directory contacts are never destinations."""
from enum import Enum


class Channel(str, Enum):
    EMAIL = "email"
    SMS = "sms"
    WHATSAPP = "whatsapp"


# These are internal service paths, not URLs supplied by a caller.
_ENDPOINTS = {
    Channel.EMAIL: "/internal/mock/email",
    Channel.SMS: "/internal/mock/sms",
    Channel.WHATSAPP: "/internal/mock/whatsapp",
}
_ALIASES = frozenset({"citizen-demo", "supervisor-demo", "department-demo"})


def resolve_recipient(alias: str, channel: Channel) -> str:
    if alias not in _ALIASES or channel not in _ENDPOINTS:
        raise ValueError("Unapproved mock recipient or channel")
    return _ENDPOINTS[channel]

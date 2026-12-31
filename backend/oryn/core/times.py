from datetime import datetime
from zoneinfo import ZoneInfo


def said(at: datetime, tz: ZoneInfo | str) -> str:
    """A time as people there say it: "Tue Dec 29, 9:00 AM"."""
    local = at.astimezone(ZoneInfo(tz) if isinstance(tz, str) else tz)
    return f"{local:%a %b} {local.day}, {local.hour % 12 or 12}:{local:%M %p}"

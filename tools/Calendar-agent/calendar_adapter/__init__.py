"""Provider adapter boundary for calendar operations."""

from .protocol import CalendarProvider, ExternalCalendarEvent, ProviderOutcomeUnknown

__all__ = ["CalendarProvider", "ExternalCalendarEvent", "ProviderOutcomeUnknown"]

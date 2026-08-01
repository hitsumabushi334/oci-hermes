"""Local searchable references owned by the Calendar Agent."""

from .models import EventReference, ReferencePage
from .repository import ReferenceRepository

__all__ = ["EventReference", "ReferencePage", "ReferenceRepository"]

from .fake import FakeMailProvider
from .gmail import HermesGmailError, HermesGmailProvider
from .protocol import ExternalMailResource, MailDraft, MailProvider, ProviderOutcomeUnknown

__all__ = [
    "ExternalMailResource",
    "FakeMailProvider",
    "HermesGmailError",
    "HermesGmailProvider",
    "MailDraft",
    "MailProvider",
    "ProviderOutcomeUnknown",
]

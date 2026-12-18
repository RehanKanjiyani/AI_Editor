from __future__ import annotations

class AIVEError(Exception):
    '''Base error for AI-Video-Editor.'''

class ConfigurationError(AIVEError):
    pass

class InvalidIdentifierError(AIVEError):
    '''An identifier (e.g. project_id) is unsafe to use in a filesystem path.'''

class ProviderError(AIVEError):
    def __init__(self, provider: str, message: str, status_code: int | None = None) -> None:
        self.provider = provider
        self.status_code = status_code
        tag = f"[{provider} HTTP {status_code}]" if status_code else f"[{provider}]"
        super().__init__(f"{tag} {message}")

class ProviderAuthError(ProviderError):
    pass

class ProviderRateLimitError(ProviderError):
    pass

class MediaDownloadError(AIVEError):
    pass

class WorkflowStateError(AIVEError):
    pass

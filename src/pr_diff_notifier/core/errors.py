from __future__ import annotations

EXIT_SUCCESS = 0
EXIT_POLICY_VIOLATION = 1
EXIT_CONFIGURATION = 2
EXIT_ANALYSIS = 3
EXIT_NOTIFICATION = 4


class NotifierError(Exception):
    exit_code = EXIT_ANALYSIS
    category = "error"
    default_message = "Operation failed."

    def __init__(self, message: str | None = None) -> None:
        self.public_message = message or self.default_message
        super().__init__(self.public_message)


class ConfigurationError(NotifierError):
    exit_code = EXIT_CONFIGURATION
    category = "configuration"
    default_message = "Configuration error."


class GitError(NotifierError):
    exit_code = EXIT_ANALYSIS
    category = "git"
    default_message = "Git operation failed."


class AnalysisError(NotifierError):
    exit_code = EXIT_ANALYSIS
    category = "analysis"
    default_message = "Analysis failed."


class AnalysisLimitError(AnalysisError):
    exit_code = EXIT_ANALYSIS
    category = "analysis"
    default_message = "Analysis limit exceeded."


class RenderingError(NotifierError):
    exit_code = EXIT_ANALYSIS
    category = "rendering"
    default_message = "Report rendering failed."


class NotificationError(NotifierError):
    exit_code = EXIT_NOTIFICATION
    category = "notification"
    default_message = "Notification delivery failed."


class PolicyViolationError(NotifierError):
    exit_code = EXIT_POLICY_VIOLATION
    category = "policy"
    default_message = "Blocking policy violation detected."

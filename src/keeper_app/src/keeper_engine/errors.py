class KeeperEngineError(Exception):
    """Base error for the maintenance engine."""


class InvalidIdentifierError(KeeperEngineError):
    """Raised before unsafe identifiers can reach Impala SQL."""


class UnsupportedTableError(KeeperEngineError):
    """Raised when a table needs an execution policy not implemented yet."""


class QualityCheckError(KeeperEngineError):
    """Raised when a destructive step would violate the quality policy."""


class ConfirmationError(KeeperEngineError):
    """Raised when a destructive request was not explicitly confirmed."""


class MetadataError(KeeperEngineError):
    """Raised when Impala metadata cannot be interpreted safely."""


class RecoveryRequiredError(KeeperEngineError):
    """Raised when Keeper preserves assets but needs a later recovery attempt."""


class ManualRecoveryError(RecoveryRequiredError):
    """Raised when the observed catalog state is unsafe to resolve automatically."""


class OperationCancelledError(KeeperEngineError):
    """Raised when a user requests cancellation of an active operation."""


class TableLockedError(RecoveryRequiredError):
    """Raised when another Keeper instance is recreating the same table."""

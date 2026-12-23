"""Everything the ledger can refuse, with the HTTP status the API answers with."""


class LedgerError(Exception):
    status = 400


class InsufficientFunds(LedgerError):
    pass


class SameAccount(LedgerError):
    pass


class AccountNotFound(LedgerError):
    status = 404


class AccountExists(LedgerError):
    status = 409


class AccountAlreadyFrozen(LedgerError):
    status = 409


class RequestReused(LedgerError):
    """The same request_id was sent again with different contents."""
    status = 409


class OrderingViolation(LedgerError):
    """An event arrived out of sequence."""
    status = 503


class TransferMismatch(LedgerError):
    """A transfer was received that nobody sent, or with a different amount."""
    status = 503


class LogDamaged(LedgerError):
    """The stored events cannot be read or do not add up."""
    status = 503


class StoreUnavailable(LedgerError):
    status = 503


class Conflict(LedgerError):
    """Someone else wrote to the ledger first."""
    status = 503

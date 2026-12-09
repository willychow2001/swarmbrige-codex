"""Pure outcome normalization for native status, cancellation, and cleanup races.

Sequence numbers are positive integers from one host-owned ordered event stream.
An equal cancellation/completion sequence is ambiguous. Provider status and its
completion sequence must be supplied together. No process, Docker, auth, or file
operation occurs here.

``cancelled_by_supervisor`` records host intent, requested stop, and verified
container termination. It does not turn an agy ERROR/1 into a provider ack.
``release_profile`` requires both terminal cleanup and a resolved outcome; even
a terminated container retains its lease when the outcome is inconclusive.
"""

_PROVIDER_STATUSES = ("SUCCESS", "ERROR", "INTERRUPTED")
_RESOLVED = ("completed", "failed", "cancelled_by_supervisor", "cancelled_by_provider")


def _sequence(value, name):
    if value is not None and (type(value) is not int or value <= 0):
        raise ValueError(name + " must be a positive integer or None")


def assess_outcome(*, cancel_sequence, completion_sequence, provider_status,
                   container_terminal, stop_requested):
    """Return outcome, cleanup/ack evidence, and profile-release permission.

    SUCCESS that completed strictly before cancellation wins the result race.
    Later SUCCESS cannot undo an already requested supervisor cancellation.
    Native INTERRUPTED after cancellation can establish provider cancellation
    without a separate host stop, but still needs terminal-container proof.
    Unrequested interruption and unknown results remain inconclusive.
    """
    _sequence(cancel_sequence, "cancel_sequence")
    _sequence(completion_sequence, "completion_sequence")
    if provider_status is not None and (
            type(provider_status) is not str or provider_status not in _PROVIDER_STATUSES):
        raise ValueError("provider_status must be SUCCESS, ERROR, INTERRUPTED, or None")
    if (provider_status is None) != (completion_sequence is None):
        raise ValueError("provider_status and completion_sequence must be supplied together")
    if type(container_terminal) is not bool or type(stop_requested) is not bool:
        raise ValueError("container_terminal and stop_requested must be booleans")

    acknowledged = provider_status == "INTERRUPTED"
    success_wins = provider_status == "SUCCESS" and (
        cancel_sequence is None or completion_sequence < cancel_sequence)

    if not container_terminal:
        # A status/ack alone cannot prove that tool descendants have stopped.
        outcome = "cancelling" if (
            not success_wins and cancel_sequence is not None
            and (stop_requested or acknowledged)) else "cleanup_pending"
    elif success_wins:
        outcome = "completed"
    elif cancel_sequence is not None:
        if completion_sequence == cancel_sequence:
            outcome = "inconclusive"
        elif stop_requested:
            outcome = "cancelled_by_supervisor"
        elif acknowledged and completion_sequence > cancel_sequence:
            outcome = "cancelled_by_provider"
        else:
            outcome = "inconclusive"
    elif provider_status == "ERROR":
        outcome = "failed"
    else:
        outcome = "inconclusive"

    return {
        "outcome": outcome,
        "cleanup_verified": container_terminal,
        "provider_cancel_acknowledged": acknowledged,
        "release_profile": container_terminal and outcome in _RESOLVED,
    }

"""Gate pass approval flow (CM / RE). Deterministic code only; the model is never in the approval path.

See docs/APPROVALS.md. Public entry points: Engine (create_pass, handle, due_actions) and glue
(register, interceptor, dispatch, tick).
"""
from zevbot.approvals.engine import (AWAIT_CM, AWAIT_PROCEED, AWAIT_RE, CANCELLED, DONE, EXPIRED, REJECTED,
                                    ApprovalError, Engine)

__all__ = ["Engine", "ApprovalError", "AWAIT_PROCEED", "AWAIT_CM", "AWAIT_RE", "DONE", "REJECTED",
           "CANCELLED", "EXPIRED"]

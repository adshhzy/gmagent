from __future__ import annotations

from ..contracts import ValidationContext, Violation


def validate_concurrency(context: ValidationContext) -> tuple[Violation, ...]:
    if context.message_active:
        return ()
    return (Violation(
        code="SOURCE_MESSAGE_STALE",
        path="message_id",
        message="源消息已撤回、失效或被更新，动作计划不可执行。",
        details={
            "message_id": context.message_id,
            "message_revision": context.message_revision,
        },
    ),)


__all__ = ["validate_concurrency"]

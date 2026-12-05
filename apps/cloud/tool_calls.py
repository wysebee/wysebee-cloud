"""Each person's tool calls, counted per calendar month (2026-11-03, the person's call;
``GET /ai-turns`` until 2026-11-14, when it became ``GET /tool-calls``). They were **credits**, priced by the plans, until
2026-11-21: now a statistic, with no limit here. A deployment's extension may set one
(apps/cloud/extensions.py): its policy is asked before each tool that counts runs
(``may_tool_call``, :func:`may_call`) and told of each one counted (``tool_called``).

**One is one tool call answered** (2026-11-14): every tool the person's AI app runs through
Wysebee Assistant, ``/assistant/mcp`` (apps/cloud/agent_mcp.py) — an agent's tool through
``call_agent_tool``, or one of the page tools — and every step of a scheduled task
(apps/cloud/task_runner.py). ``list_agents`` and ``list_agent_tools`` only show what there
is: not counted. A call refused or that failed is not counted.

**Per calendar month, UTC** (``YYYY-MM``): one row per person and month in
``ai_turn_counts``, added to in one statement (an upsert, so replicas never lose a count). A
new month is a new row, so the count starts over at 00:00 UTC on the 1st; earlier months
stay as history.

**Never in the way**: counting is best effort — a database that cannot be written logs a
warning and the person still gets their answer.

**Asked first**: :func:`may_call` before a tool that counts runs — Wysebee Assistant's
(apps/cloud/agent_mcp.py :func:`~apps.cloud.agent_mcp.counts`), a page's (apps/cloud/page_tools.py)
and a task's step (apps/cloud/task_runner.py). A refusal is the answer, and the tool never runs.

- ``GET /tool-calls`` — ``{month, count, resets_at, billing_url}``: the signed-in person's
  this month (0 before any), when the count starts over (the next month's first instant,
  UTC) and the website's Billing page (null unless an extension serves one).
"""

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from apps.cloud import extensions
from apps.cloud.auth import User, current_user
from apps.cloud.deps import get_session
from apps.cloud.extensions import Refusal
from apps.cloud.models import AiTurnCount
from apps.cloud.relay import public_base

logger = logging.getLogger("wysebee.cloud.tool_calls")

router = APIRouter(prefix="/v1", tags=["Tool calls"])

# The website's Billing page, after the site's address.
BILLING_PATH = "/app/#/account/billing"


def month_of(now: datetime | None = None) -> str:
    """The calendar month a moment falls in, in UTC: ``2026-11``."""
    return (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m")


def next_month(now: datetime | None = None) -> datetime:
    """When the count starts over: the first instant of the next calendar month, UTC."""
    t = (now or datetime.now(UTC)).astimezone(UTC)
    return datetime(t.year + (t.month == 12), t.month % 12 + 1, 1, tzinfo=UTC)


async def may_call(state: Any, user_id: str, now: datetime | None = None) -> Refusal | None:
    """The deployment's word on one more tool that counts for ``user_id``: None, or why not."""
    async with state.db.sessionmaker() as session:
        return await state.policy.may_tool_call(session, user_id, now or datetime.now(UTC))


async def count_one(state: Any, user_id: str, now: datetime | None = None) -> None:
    """One more tool call for ``user_id`` this month, then the policy told of it (``tool_called``).
    Never raises."""
    at = now or datetime.now(UTC)
    row = {"user_id": user_id, "month": month_of(at), "count": 1, "updated_at": at}
    statement = insert(AiTurnCount).values(**row).on_conflict_do_update(
        index_elements=[AiTurnCount.user_id, AiTurnCount.month],
        set_={"count": AiTurnCount.count + 1, "updated_at": at},
    )
    try:
        async with state.db.sessionmaker() as session:
            await session.execute(statement)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — a count must never cost the person their answer
        logger.warning("tool_call_count_failed: %s", type(exc).__name__)
        return
    try:
        async with state.db.sessionmaker() as session:
            await state.policy.tool_called(session, user_id, at)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — nor the deployment's bookkeeping
        logger.warning("tool_call_policy_failed: %s", type(exc).__name__)


@router.get("/tool-calls")
async def this_month(request: Request, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    now = datetime.now(UTC)
    month = month_of(now)
    row = await session.get(AiTurnCount, (user.sub, month))
    return {
        "month": month,
        "count": row.count if row is not None else 0,
        "resets_at": next_month(now).isoformat(),
        # The Billing page, where an extension serves one (apps/cloud/extensions.py).
        "billing_url": public_base(request) + BILLING_PATH if extensions.web_features(request.app.state.extensions).get("billing") else None,
    }

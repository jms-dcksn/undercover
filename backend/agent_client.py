"""Bounded, post-commit notifications to the independent agent service."""

import logging
import os

import httpx

logger = logging.getLogger(__name__)


def agent_url() -> str:
    return os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002")


async def notify(kind: str, identifier: str) -> None:
    """Saved work remains pending when notification delivery fails."""
    try:
        async with httpx.AsyncClient(base_url=agent_url(), timeout=1) as client:
            path = (
                f"/claims/{identifier}/resume"
                if kind == "claim"
                else f"/runs/{identifier}/start"
            )
            response = await client.post(path, json={})
            response.raise_for_status()
    except httpx.HTTPError:
        logger.warning("Agent unavailable; saved work will resume when it returns.")

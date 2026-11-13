"""Named synchronous claim execution wrapper."""

from agent import checkpoints, graph, http


def run(claim_id: str, thread_id: str, llm=None) -> str:
    with http.sync_backend() as client:
        response = client.get(f"/api/claims/{claim_id}/run")
        response.raise_for_status()
        attempt = response.json()
    if attempt["thread_id"] != thread_id or attempt["state"] not in (
        "running",
        "paused",
    ):
        raise ValueError("Claim thread does not match a resumable attempt.")
    with checkpoints.saver() as saver:
        finished = graph.execute(attempt, saver, llm)
    return "Decision recorded." if finished else "Waiting for sign-off."

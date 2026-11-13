"""Synchronous claim tools; business data always travels through HTTP."""

from langchain_core.tools import BaseTool, tool

from agent.http import ClaimHTTP
from payout_models import Benefit, Line


def claim_tools(client, claim_id: str, run_id: str) -> list[BaseTool]:
    path = f"/api/claims/{claim_id}"
    call = ClaimHTTP(client, path, run_id).call

    @tool
    def read_claim() -> str:
        """Read the claim, documents, policy, plan and customer history."""
        return call("Read claim and supporting records", "GET", path, None)

    @tool
    def list_sections(document: str) -> str:
        """List numbered headings for wording or manual."""
        return call(
            "List document sections", "GET", f"/api/documents/{document}/sections", None
        )

    @tool
    def search_sections(query: str) -> str:
        """Search both documents for section references and snippets."""
        return call(
            "Search document sections",
            "POST",
            "/api/documents/search",
            {"query": query},
        )

    @tool
    def read_section(document: str, section: int) -> str:
        """Read and save a complete versioned section for this attempt."""
        return call(
            "Read document section",
            "POST",
            f"{path}/runs/{run_id}/sections",
            {"document": document, "section": section},
        )

    @tool
    def read_company() -> str:
        """Read the currency and payout approval limit."""
        return call("Read payout approval limit", "GET", "/api/company", None)

    @tool
    def calculate_payout(
        benefit: Benefit, lines: list[Line], paid_by_others: str
    ) -> str:
        """Calculate covered lines under the stored policy and plan rules."""
        return call(
            "Calculate payout",
            "POST",
            f"{path}/payout-calculation",
            {
                "benefit": benefit,
                "lines": [line.model_dump(mode="json") for line in lines],
                "paid_by_others": paid_by_others,
            },
        )

    return [
        read_claim,
        list_sections,
        search_sections,
        read_section,
        read_company,
        calculate_payout,
    ]

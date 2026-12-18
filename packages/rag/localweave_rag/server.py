"""Strict stdio MCP surface for LocalWeave RAG tools."""

from __future__ import annotations

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from .service import get_service

mcp = FastMCP(
    "LocalWeave QwenStack RAG",
    instructions=(
        "Search and query the local LocalWeave repository, synchronize its index, "
        "or ask Ornith to create a reviewable patch proposal. No tool applies code."
    ),
    strict_input_validation=True,
    mask_error_details=False,
)

Query = Annotated[
    str,
    Field(
        min_length=1,
        max_length=4_000,
        description="Natural-language repository question or search query.",
    ),
]
ChangeRequest = Annotated[
    str,
    Field(
        min_length=1,
        max_length=4_000,
        description=(
            "Requested change to the RAG subsystem; generated patches remain "
            "limited to rag/ and are stored for review, not applied."
        ),
    ),
]
TopK = Annotated[
    int,
    Field(
        ge=1,
        le=10,
        description="Maximum reranked excerpts to return; defaults to 5.",
    ),
]
FullSync = Annotated[
    bool,
    Field(
        description=(
            "When true, discard and rebuild the vector index; otherwise update "
            "only added, changed, and deleted tracked files."
        )
    ),
]
PathHint = Annotated[
    str,
    Field(
        min_length=1,
        max_length=300,
        description="Repository-relative path hint used only to improve retrieval.",
    ),
]
PathHints = Annotated[
    list[PathHint] | None,
    Field(
        max_length=20,
        description=(
            "Optional repository-relative path hints; they grant no filesystem "
            "access and cannot expand the rag/-only patch boundary."
        ),
    ),
]


@mcp.tool(
    description=(
        "Search indexed LocalWeave source and documentation. Use for relevant "
        "repository excerpts; do not use to generate an answer or modify files."
    ),
    annotations={"readOnlyHint": True, "idempotentHint": True},
    timeout=180,
)
async def rag_search(query: Query, top_k: TopK = 5) -> list[dict[str, object]]:
    return await get_service().search(query, top_k)


@mcp.tool(
    description=(
        "Ask Ornith a grounded question about LocalWeave using retrieved context. "
        "Returns citations and never modifies repository files."
    ),
    annotations={"readOnlyHint": True, "idempotentHint": False},
    timeout=420,
)
async def rag_ask(query: Query) -> dict[str, object]:
    return await get_service().ask(query)


@mcp.tool(
    description=(
        "Synchronize the rebuildable local RAG index with eligible Git-tracked "
        "files. This mutates only ~/.localweave/rag index data, never the repository."
    ),
    annotations={"readOnlyHint": False, "idempotentHint": True},
    timeout=900,
)
async def rag_sync(full: FullSync = False) -> dict[str, object]:
    return await get_service().sync(full=full)


@mcp.tool(
    description=(
        "Report RAG index, model, device, and synchronization status without "
        "loading Ornith or changing repository files."
    ),
    annotations={"readOnlyHint": True, "idempotentHint": True},
    timeout=30,
)
async def rag_status() -> dict[str, object]:
    return await get_service().status()


@mcp.tool(
    description=(
        "Ask Ornith to create a stored unified-diff proposal limited to rag/. "
        "This writes proposal metadata outside Git but does not apply the patch."
    ),
    annotations={"readOnlyHint": False, "idempotentHint": False},
    timeout=420,
)
async def rag_propose_change(
    request: ChangeRequest,
    paths: PathHints = None,
) -> dict[str, object]:
    return await get_service().propose(request, paths)


def main() -> None:
    mcp.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()

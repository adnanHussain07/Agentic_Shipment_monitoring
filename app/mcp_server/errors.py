"""Errors a model can read and act on, never a stack trace."""

from mcp.types import CallToolResult, TextContent
from shipdesk_core.schemas import ToolError

from app.mcp_server.roles import Scope


def error_result(error: ToolError) -> CallToolResult:
    # note: text only. structured content has to match the tool's output schema
    return CallToolResult(
        content=[TextContent(type="text", text=error.model_dump_json())], is_error=True
    )


def missing_scope(scope: Scope) -> ToolError:
    return ToolError(
        error="unauthorized", message=f"This needs the scope {scope}.", retryable=False
    )


def bad_token(why: str) -> ToolError:
    return ToolError(error="unauthorized", message=why, retryable=False)


def unavailable(name: str) -> ToolError:
    return ToolError(error="upstream_unavailable", message=f"{name} failed.", retryable=True)

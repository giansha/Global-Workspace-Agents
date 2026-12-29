"""Unified tool specification, OpenAI schema export, and async dispatch registry."""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from gwa.permissions.policy import PermissionEngine

_APPROVAL_ID_RE = re.compile(r"\b(apr-[0-9a-f]+)\b")


@dataclass(slots=True, frozen=True)
class ToolContext:
    """Execution channel and optional thread/intent metadata for a tool invocation."""

    channel: Literal["chat", "autonomous"]
    thread_id: str | None = None
    intent: str = ""


@dataclass(slots=True)
class ToolResult:
    """Normalized outcome returned by every GWA tool invocation."""

    success: bool
    output: str
    summary: str
    novelty_score: float = 0.0
    mutates_workspace: bool = False
    data: dict[str, Any] | None = None


@dataclass(slots=True)
class ToolSpec:
    """Tool metadata, JSON Schema parameters, and execution handler."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Awaitable[ToolResult] | ToolResult]
    mutates_workspace: bool = False
    source: str = "builtin"
    risk_level: str = "read"

    def to_openai_schema(self) -> dict[str, Any]:
        """Export this tool as a standard OpenAI function-calling schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """Registry that validates tool lookups, exports schemas, and dispatches calls."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._permission_engine: PermissionEngine | None = None

    def set_permission_engine(self, engine: PermissionEngine | None) -> None:
        """Attach (or clear) the unified PermissionEngine used to gate execute()."""
        self._permission_engine = engine

    def register(self, spec: ToolSpec) -> None:
        """Register (or replace) a tool specification by name."""
        self._tools[spec.name] = spec

    def unregister_by_source(self, source: str) -> int:
        """Remove all registered tools matching ``source`` and return count removed."""
        to_remove = [name for name, spec in self._tools.items() if spec.source == source]
        for name in to_remove:
            del self._tools[name]
        return len(to_remove)

    def get(self, name: str) -> ToolSpec | None:
        """Look up a registered ToolSpec by name."""
        return self._tools.get(name)

    def names(self) -> list[str]:
        """Return registered tool names in registration order."""
        return list(self._tools.keys())

    def openai_schemas(self, allowed_names: set[str] | None = None) -> list[dict[str, Any]]:
        """Export OpenAI tool schemas, optionally filtered to ``allowed_names``."""
        schemas: list[dict[str, Any]] = []
        for name, spec in self._tools.items():
            if allowed_names is not None and name not in allowed_names:
                continue
            schemas.append(spec.to_openai_schema())
        return schemas

    def is_workspace_mutating(self, name: str) -> bool:
        """Return whether the named tool may mutate ``workspace/``."""
        spec = self._tools.get(name)
        return bool(spec.mutates_workspace) if spec is not None else False

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        ctx: ToolContext | None = None,
    ) -> ToolResult:
        """Execute a registered tool with permission gating and defensive error wrapping."""
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(
                success=False,
                output=f"Unknown tool: {name}",
                summary=f"unknown tool: {name}",
            )

        if arguments is None:
            kwargs: dict[str, Any] = {}
        elif isinstance(arguments, dict):
            kwargs = arguments
        else:
            return ToolResult(
                success=False,
                output=f"Invalid arguments for tool '{name}': expected object, got {type(arguments).__name__}",
                summary=f"{name} invalid arguments",
                mutates_workspace=spec.mutates_workspace,
            )

        if self._permission_engine is not None:
            effective_ctx = ctx if ctx is not None else ToolContext(channel="autonomous")
            allowed, message = await self._permission_engine.authorize_and_wait(
                spec,
                kwargs,
                effective_ctx,
            )
            if not allowed:
                if "queued as" in message:
                    match = _APPROVAL_ID_RE.search(message)
                    summary = (
                        f"approval queued: {name} ({match.group(1)})"
                        if match
                        else f"approval queued: {name}"
                    )
                else:
                    summary = f"permission denied: {name}"
                return ToolResult(
                    success=False,
                    output=message,
                    summary=summary,
                    mutates_workspace=False,
                )

        try:
            outcome = spec.handler(**kwargs)
            if inspect.isawaitable(outcome):
                result = await outcome
            else:
                result = outcome
        except TypeError as exc:
            return ToolResult(
                success=False,
                output=f"Invalid arguments for tool '{name}': {exc}",
                summary=f"{name} argument error",
            )
        except Exception as exc:  # pragma: no cover - defensive boundary
            return ToolResult(
                success=False,
                output=f"Tool '{name}' failed: {exc}",
                summary=f"{name} failed: {type(exc).__name__}",
            )

        if not isinstance(result, ToolResult):
            return ToolResult(
                success=False,
                output=f"Tool '{name}' returned unexpected type: {type(result).__name__}",
                summary=f"{name} invalid return type",
            )

        if spec.mutates_workspace and not result.mutates_workspace:
            result.mutates_workspace = True
        return result

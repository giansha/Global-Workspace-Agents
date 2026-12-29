"""Declarative TOML tool permission policy engine and approval queue."""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import inspect
import json
import logging
import os
import re
import tempfile
import threading
import tomllib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

import tomli_w

from gwa.storage.db import StateStore
from gwa.storage.models import PermissionApproval

if TYPE_CHECKING:
    from gwa.tools.registry import ToolContext, ToolSpec

logger = logging.getLogger(__name__)

VALID_EFFECTS: frozenset[str] = frozenset({"allow", "ask", "deny"})
VALID_CHANNELS: frozenset[str] = frozenset({"*", "chat", "autonomous"})
VALID_REMEMBER_SCOPES: frozenset[str] = frozenset({"once", "session", "rule"})
DEFAULT_POLICY: dict[str, str] = {"chat": "ask", "autonomous": "deny"}


def canonical_args_hash(tool_name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    """Return ``(tool_name, sha256_hex)`` over canonical sorted-key JSON args."""
    filtered = {k: v for k, v in arguments.items() if k not in ("purpose", "intent")}
    target = filtered if filtered else arguments
    canonical = json.dumps(
        target,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return (tool_name, digest)


@dataclass(slots=True)
class PermissionRule:
    """Single declarative rule loaded from or persisted to ``permissions.toml``."""

    id: str
    channel: str
    tool: str | list[str]
    effect: str
    reason: str = ""
    path_prefix: str | None = None
    domain_allowlist: list[str] | None = None
    domain_denylist: list[str] | None = None
    command_prefix: list[str] | None = None
    command_regex: str | None = None

    def __post_init__(self) -> None:
        self.id = str(self.id).strip()
        if not self.id:
            raise ValueError("Permission rule 'id' must not be empty.")
        if self.channel not in VALID_CHANNELS:
            raise ValueError(
                f"Invalid rule channel {self.channel!r} (expected one of {sorted(VALID_CHANNELS)})"
            )
        if self.effect not in VALID_EFFECTS:
            raise ValueError(
                f"Invalid rule effect {self.effect!r} (expected one of {sorted(VALID_EFFECTS)})"
            )
        if isinstance(self.tool, str):
            if not self.tool.strip():
                raise ValueError("Permission rule 'tool' must not be empty.")
        elif isinstance(self.tool, list):
            if not self.tool or not all(isinstance(t, str) and t.strip() for t in self.tool):
                raise ValueError("Permission rule 'tool' list must contain non-empty strings.")
        else:
            raise ValueError("Permission rule 'tool' must be a string or list of strings.")
        if self.command_regex is not None:
            re.compile(self.command_regex)

    def to_dict(self) -> dict[str, Any]:
        """Serialize rule to a TOML-safe dict omitting unset optional matchers."""
        data: dict[str, Any] = {
            "id": self.id,
            "channel": self.channel,
            "tool": list(self.tool) if isinstance(self.tool, list) else self.tool,
            "effect": self.effect,
        }
        if self.path_prefix is not None:
            data["path_prefix"] = self.path_prefix
        if self.domain_allowlist is not None:
            data["domain_allowlist"] = list(self.domain_allowlist)
        if self.domain_denylist is not None:
            data["domain_denylist"] = list(self.domain_denylist)
        if self.command_prefix is not None:
            data["command_prefix"] = list(self.command_prefix)
        if self.command_regex is not None:
            data["command_regex"] = self.command_regex
        if self.reason:
            data["reason"] = self.reason
        return data


@dataclass(slots=True, frozen=True)
class PermissionDecision:
    """Outcome of evaluating ``permissions.toml`` rules for a single tool call."""

    effect: Literal["allow", "ask", "deny"]
    rule_id: str | None = None
    reason: str = ""


def _host_matches(host: str, pattern: str) -> bool:
    cleaned = pattern.strip().lower().lstrip(".")
    if not cleaned:
        return False
    return host == cleaned or host.endswith(f".{cleaned}")


def _rule_matches_tool(rule_tool: str | list[str], tool_name: str) -> bool:
    patterns = [rule_tool] if isinstance(rule_tool, str) else rule_tool
    return any(fnmatch.fnmatchcase(tool_name, pat) for pat in patterns)


_SHELL_CHAIN_RE = re.compile(r"(&&|\|\||[;|`\r\n]|<\(|\$\()")
_SHELL_SPLIT_RE = re.compile(r"(?:&&|\|\||[;|\r\n])+")


def _single_command_prefix_matches(cmd_segment: str, prefixes: list[str]) -> bool:
    cmd = cmd_segment.lstrip()
    for prefix in prefixes:
        if not prefix:
            continue
        if (
            cmd == prefix
            or cmd.startswith(f"{prefix} ")
            or cmd.startswith(f"{prefix}\t")
            or (prefix.endswith((" ", "/", "=")) and cmd.startswith(prefix))
        ):
            return True
    return False


def _command_prefix_matches(raw_cmd: str, prefixes: list[str], *, effect: str) -> bool:
    if effect == "allow":
        # Never allow shell chaining, piping, newlines, or command substitution to bypass a prefix allowlist.
        if _SHELL_CHAIN_RE.search(raw_cmd):
            return False
        return _single_command_prefix_matches(raw_cmd, prefixes)
    # For deny/ask rules, match if ANY chained segment starts with a targeted prefix.
    segments = [seg for seg in _SHELL_SPLIT_RE.split(raw_cmd) if seg.strip()]
    return any(_single_command_prefix_matches(seg, prefixes) for seg in segments)


def _rule_matches_args(rule: PermissionRule, arguments: dict[str, Any], workspace_dir: Path) -> bool:
    if rule.path_prefix is not None:
        raw_path = arguments.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return False
        ws_root = workspace_dir.resolve()
        candidate = Path(raw_path.strip())
        resolved = candidate.resolve() if candidate.is_absolute() else (ws_root / candidate).resolve()
        if not resolved.is_relative_to(ws_root):
            return False
        rel = resolved.relative_to(ws_root).as_posix()
        norm_prefix = rule.path_prefix.strip().replace("\\", "/")
        while norm_prefix.startswith("./"):
            norm_prefix = norm_prefix[2:]
        norm_prefix = norm_prefix.rstrip("/")
        if norm_prefix and not (rel == norm_prefix or rel.startswith(f"{norm_prefix}/")):
            return False

    if rule.domain_allowlist is not None:
        raw_url = arguments.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            return False
        host = (urlparse(raw_url.strip()).hostname or "").lower()
        if not host or not any(_host_matches(host, pat) for pat in rule.domain_allowlist):
            return False

    if rule.domain_denylist is not None:
        raw_url = arguments.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            return False
        host = (urlparse(raw_url.strip()).hostname or "").lower()
        if not host or not any(_host_matches(host, pat) for pat in rule.domain_denylist):
            return False

    if rule.command_prefix is not None:
        raw_cmd = arguments.get("command")
        if not isinstance(raw_cmd, str) or not _command_prefix_matches(
            raw_cmd, rule.command_prefix, effect=rule.effect
        ):
            return False

    if rule.command_regex is not None:
        raw_cmd = arguments.get("command")
        if not isinstance(raw_cmd, str) or re.search(rule.command_regex, raw_cmd) is None:
            return False

    return True


def _parse_rule(raw: dict[str, Any]) -> PermissionRule:
    return PermissionRule(
        id=str(raw["id"]),
        channel=str(raw.get("channel", "*")),
        tool=raw["tool"],
        effect=str(raw["effect"]),
        reason=str(raw.get("reason", "")),
        path_prefix=raw.get("path_prefix"),
        domain_allowlist=list(raw["domain_allowlist"]) if "domain_allowlist" in raw else None,
        domain_denylist=list(raw["domain_denylist"]) if "domain_denylist" in raw else None,
        command_prefix=list(raw["command_prefix"]) if "command_prefix" in raw else None,
        command_regex=raw.get("command_regex"),
    )


class PermissionEngine:
    """Evaluates declarative TOML tool rules and manages live/queued approvals."""

    def __init__(
        self,
        permissions_path: Path,
        store: StateStore,
        workspace_dir: Path,
        approval_timeout_sec: float = 120,
        on_approval_requested: Callable[[PermissionApproval], Awaitable[None] | None] | None = None,
    ) -> None:
        self.permissions_path = Path(permissions_path)
        self.store = store
        self.workspace_dir = Path(workspace_dir)
        self.approval_timeout_sec = approval_timeout_sec
        self._on_approval_requested = on_approval_requested

        self._lock = threading.RLock()
        self.version: int = 1
        self.defaults: dict[str, str] = dict(DEFAULT_POLICY)
        self.rules: list[PermissionRule] = []

        self._session_allows: set[tuple[str, str]] = set()
        self._once_tokens: dict[tuple[str, str], int] = {}
        self._waiters: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event, dict[str, Any]]] = {}

        self.reload()

    def reload(self) -> None:
        """Reload ``permissions.toml`` from disk into memory."""
        with self._lock:
            if not self.permissions_path.is_file():
                self.version = 1
                self.defaults = dict(DEFAULT_POLICY)
                self.rules = []
                return

            raw = tomllib.loads(self.permissions_path.read_text(encoding="utf-8"))
            self.version = int(raw.get("version", 1))

            raw_defaults = raw.get("defaults", {}) or {}
            defaults = dict(DEFAULT_POLICY)
            for ch in ("chat", "autonomous"):
                if ch in raw_defaults:
                    val = str(raw_defaults[ch])
                    if val not in VALID_EFFECTS:
                        raise ValueError(
                            f"Invalid default effect for channel {ch!r}: {val!r}"
                        )
                    defaults[ch] = val
            self.defaults = defaults

            parsed_rules: list[PermissionRule] = []
            seen_ids: set[str] = set()
            for entry in raw.get("rules", []) or []:
                rule = _parse_rule(entry)
                if rule.id in seen_ids:
                    raise ValueError(f"Duplicate permission rule id: {rule.id!r}")
                seen_ids.add(rule.id)
                parsed_rules.append(rule)
            self.rules = parsed_rules

    def _save_locked(self) -> None:
        """Atomically persist current policy state to ``permissions.toml``."""
        self.permissions_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "version": self.version,
            "defaults": dict(self.defaults),
            "rules": [r.to_dict() for r in self.rules],
        }
        rendered = tomli_w.dumps(payload)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.permissions_path.parent),
            prefix=".permissions.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(rendered)
            os.replace(tmp_name, self.permissions_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def evaluate(
        self,
        spec: ToolSpec,
        arguments: dict[str, Any],
        ctx: ToolContext,
    ) -> PermissionDecision:
        """Evaluate policy rules using deny-wins + last-match override semantics."""
        with self._lock:
            matched: list[PermissionRule] = []
            for rule in self.rules:
                if rule.channel not in ("*", ctx.channel):
                    continue
                if not _rule_matches_tool(rule.tool, spec.name):
                    continue
                if not _rule_matches_args(rule, arguments, self.workspace_dir):
                    continue
                matched.append(rule)

            # Precedence 1: Any matching explicit deny rule always wins.
            for rule in matched:
                if rule.effect == "deny":
                    reason = rule.reason or f"Denied by rule '{rule.id}'"
                    return PermissionDecision(effect="deny", rule_id=rule.id, reason=reason)

            # Precedence 2: Last matching allow/ask rule overrides earlier baseline rules.
            if matched:
                last = matched[-1]
                effect: Literal["allow", "ask", "deny"] = (
                    "allow" if last.effect == "allow" else "ask"
                )
                return PermissionDecision(effect=effect, rule_id=last.id, reason=last.reason)

            # Precedence 3: Channel default fallback.
            fallback_raw = self.defaults.get(ctx.channel, "deny")
            fallback: Literal["allow", "ask", "deny"] = (
                "allow"
                if fallback_raw == "allow"
                else "ask"
                if fallback_raw == "ask"
                else "deny"
            )
            return PermissionDecision(
                effect=fallback,
                rule_id=None,
                reason=f"Default {ctx.channel} policy: {fallback}",
            )

    def _consume_once_token(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        key = canonical_args_hash(tool_name, arguments)
        with self._lock:
            remaining = self._once_tokens.get(key, 0)
            if remaining <= 0:
                return False
            if remaining == 1:
                del self._once_tokens[key]
            else:
                self._once_tokens[key] = remaining - 1
            return True

    async def authorize_and_wait(
        self,
        spec: ToolSpec,
        arguments: dict[str, Any],
        ctx: ToolContext,
    ) -> tuple[bool, str]:
        """Authorize a tool call, awaiting user approval in chat or queuing in autonomous mode."""
        decision = self.evaluate(spec, arguments, ctx)

        if decision.effect == "allow":
            logger.debug(
                "permission allow tool=%s channel=%s rule=%s",
                spec.name,
                ctx.channel,
                decision.rule_id,
            )
            return (True, decision.reason or "allowed")

        if decision.effect == "deny":
            logger.info(
                "permission deny tool=%s channel=%s rule=%s reason=%s",
                spec.name,
                ctx.channel,
                decision.rule_id,
                decision.reason,
            )
            return (False, decision.reason or f"Permission denied for tool '{spec.name}'.")

        # effect == "ask": check transient session approval and single-use once tokens.
        with self._lock:
            if (ctx.channel, spec.name) in self._session_allows:
                logger.info(
                    "permission ask->session_allow tool=%s channel=%s",
                    spec.name,
                    ctx.channel,
                )
                return (True, f"allowed by session approval: {spec.name}")

        if self._consume_once_token(spec.name, arguments):
            logger.info(
                "permission ask->once_allow tool=%s channel=%s",
                spec.name,
                ctx.channel,
            )
            return (True, f"allowed by one-time approval: {spec.name}")

        agent_intent = ""
        if isinstance(arguments, dict):
            for key in ("purpose", "intent"):
                raw_intent = arguments.get(key)
                if isinstance(raw_intent, str) and raw_intent.strip():
                    agent_intent = raw_intent.strip()
                    break
        if not agent_intent and getattr(ctx, "intent", ""):
            agent_intent = ctx.intent.strip()

        reason = agent_intent or decision.reason or f"Tool '{spec.name}' requires approval."
        approval = self.store.create_approval(
            channel=ctx.channel,
            tool_name=spec.name,
            args=arguments,
            reason=reason,
        )

        # Register chat waiter BEFORE invoking callback so synchronous resolvers cannot race.
        event: asyncio.Event | None = None
        outcome: dict[str, Any] = {}
        if ctx.channel == "chat":
            loop = asyncio.get_running_loop()
            event = asyncio.Event()
            with self._lock:
                self._waiters[approval.id] = (loop, event, outcome)

        if self._on_approval_requested is not None:
            try:
                cb_result = self._on_approval_requested(approval)
                if inspect.isawaitable(cb_result):
                    await cb_result
            except Exception:
                logger.exception("on_approval_requested callback failed for %s", approval.id)

        if ctx.channel == "autonomous":
            logger.info(
                "permission ask->queued id=%s tool=%s channel=autonomous",
                approval.id,
                spec.name,
            )
            return (
                False,
                f"Tool '{spec.name}' requires user approval (queued as {approval.id}). "
                "Continue without it or try another approach.",
            )

        assert event is not None
        try:
            await asyncio.wait_for(event.wait(), timeout=self.approval_timeout_sec)
        except asyncio.TimeoutError:
            self.store.resolve_approval(
                approval.id,
                "expired",
                remember_scope=None,
                resolved_by="system:timeout",
            )
            logger.info(
                "permission ask->expired id=%s tool=%s channel=chat",
                approval.id,
                spec.name,
            )
            return (
                False,
                f"Permission denied by user (or timed out) for tool '{spec.name}' "
                f"(approval {approval.id} expired).",
            )
        finally:
            with self._lock:
                self._waiters.pop(approval.id, None)

        if outcome.get("status") == "approved":
            logger.info(
                "permission ask->approved id=%s tool=%s channel=chat remember=%s",
                approval.id,
                spec.name,
                outcome.get("remember"),
            )
            return (True, f"approved: {approval.id}")

        logger.info(
            "permission ask->denied id=%s tool=%s channel=chat",
            approval.id,
            spec.name,
        )
        return (
            False,
            f"Permission denied by user (or timed out) for tool '{spec.name}' "
            f"(approval {approval.id} denied).",
        )

    def resolve_approval(
        self,
        approval_id: str,
        decision: Literal["approve", "deny"],
        remember: Literal["once", "session", "rule"] = "once",
        resolved_by: str = "user",
    ) -> PermissionApproval | None:
        """Resolve a pending approval request and wake any waiting chat coroutine."""
        if decision == "approve":
            db_status = "approved"
        elif decision == "deny":
            db_status = "denied"
        else:
            raise ValueError(f"Invalid approval decision {decision!r} (expected 'approve' or 'deny')")

        if remember not in VALID_REMEMBER_SCOPES:
            raise ValueError(
                f"Invalid remember scope {remember!r} (expected one of {sorted(VALID_REMEMBER_SCOPES)})"
            )

        updated = self.store.resolve_approval(
            approval_id,
            db_status,
            remember_scope=remember,
            resolved_by=resolved_by,
        )
        if updated is None:
            return None

        waiter: tuple[asyncio.AbstractEventLoop, asyncio.Event, dict[str, Any]] | None
        with self._lock:
            waiter = self._waiters.get(approval_id)
            if db_status == "approved":
                if remember == "session":
                    self._session_allows.add((updated.channel, updated.tool_name))
                elif remember == "once" and waiter is None:
                    args = json.loads(updated.args_json or "{}")
                    key = canonical_args_hash(updated.tool_name, args)
                    self._once_tokens[key] = self._once_tokens.get(key, 0) + 1

        if db_status == "approved" and remember == "rule":
            rule_id = f"allow-{updated.id}"
            with self._lock:
                exists = any(r.id == rule_id for r in self.rules)
            if not exists:
                self.add_rule(
                    PermissionRule(
                        id=rule_id,
                        channel=updated.channel,
                        tool=updated.tool_name,
                        effect="allow",
                        reason=f"Approved via {updated.id} by {resolved_by}",
                    )
                )

        if waiter is not None:
            loop, event, outcome = waiter
            outcome["status"] = db_status
            outcome["remember"] = remember
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is loop:
                event.set()
            else:
                loop.call_soon_threadsafe(event.set)

        return updated

    def add_rule(self, rule: PermissionRule) -> PermissionRule:
        """Append a new rule to ``permissions.toml`` and reload."""
        with self._lock:
            if any(r.id == rule.id for r in self.rules):
                raise ValueError(f"Permission rule id already exists: {rule.id!r}")
            self.rules.append(rule)
            self._save_locked()
            self.reload()
            return rule

    def remove_rule(self, rule_id: str) -> bool:
        """Remove a rule by ID from ``permissions.toml`` and reload."""
        with self._lock:
            before = len(self.rules)
            self.rules = [r for r in self.rules if r.id != rule_id]
            if len(self.rules) == before:
                return False
            self._save_locked()
            self.reload()
            return True

    def set_defaults(
        self,
        chat: str | None = None,
        autonomous: str | None = None,
    ) -> dict[str, str]:
        """Update fallback default effects for ``chat`` and/or ``autonomous`` channels."""
        with self._lock:
            if chat is not None:
                if chat not in VALID_EFFECTS:
                    raise ValueError(
                        f"Invalid default chat effect {chat!r} (expected one of {sorted(VALID_EFFECTS)})"
                    )
                self.defaults["chat"] = chat
            if autonomous is not None:
                if autonomous not in VALID_EFFECTS:
                    raise ValueError(
                        f"Invalid default autonomous effect {autonomous!r} "
                        f"(expected one of {sorted(VALID_EFFECTS)})"
                    )
                self.defaults["autonomous"] = autonomous
            self._save_locked()
            self.reload()
            return dict(self.defaults)

    def to_dict(self) -> dict[str, Any]:
        """Export current policy configuration as a JSON-serializable dict."""
        with self._lock:
            return {
                "version": self.version,
                "defaults": dict(self.defaults),
                "rules": [r.to_dict() for r in self.rules],
            }

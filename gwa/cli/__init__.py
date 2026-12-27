"""Interactive CLI and daemon entrypoint package for Global Workspace Agents v2."""

from gwa.cli.main import (
    CommandResult,
    SlashCommandHandler,
    cli,
    parse_slash_command,
    render_event_line,
    render_state_panel,
)

__all__ = [
    "CommandResult",
    "SlashCommandHandler",
    "cli",
    "parse_slash_command",
    "render_event_line",
    "render_state_panel",
]

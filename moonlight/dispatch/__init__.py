"""External CLI dispatch, stream/artifact parsers, async TaskRunner, and MCP bridge."""

from moonlight.dispatch.adapters import (
    BUILTIN_ADAPTERS,
    BuiltCommand,
    CLIAdapterSpec,
    CLIMention,
    CLIProbeResult,
    CLIRegistry,
    parse_cli_mention,
)
from moonlight.dispatch.mcp_bridge import (
    MCPBridge,
    MCPServerConfig,
    MCPToolInfo,
    build_mcp_server,
    run_mcp_stdio_server,
)
from moonlight.dispatch.parsers import (
    ArtifactKind,
    ExtractedArtifact,
    ParsedOutput,
    StreamChunk,
    detect_obsidian_closed_error,
    extract_artifacts_from_json,
    extract_artifacts_from_text,
    infer_mime_and_kind,
    is_artifact_path_allowed,
    parse_media_cli_json,
    parse_ndjson_line,
    parse_text_progress_line,
)
from moonlight.dispatch.runner import TaskRunner

__all__ = [
    "BUILTIN_ADAPTERS",
    "ArtifactKind",
    "BuiltCommand",
    "CLIAdapterSpec",
    "CLIMention",
    "CLIProbeResult",
    "CLIRegistry",
    "ExtractedArtifact",
    "MCPBridge",
    "MCPServerConfig",
    "MCPToolInfo",
    "ParsedOutput",
    "StreamChunk",
    "TaskRunner",
    "build_mcp_server",
    "detect_obsidian_closed_error",
    "extract_artifacts_from_json",
    "extract_artifacts_from_text",
    "infer_mime_and_kind",
    "is_artifact_path_allowed",
    "parse_cli_mention",
    "parse_media_cli_json",
    "parse_ndjson_line",
    "parse_text_progress_line",
    "run_mcp_stdio_server",
]

"""Input schemas shared by the tools (Pydantic constraints).

FastMCP builds each tool's JSON schema from its type hints. Constraints written here with
`Annotated[..., Field(...)]` therefore do two jobs:
  * the client/model SEES the limits in the tool schema (self-documenting API), and
  * FastMCP REJECTS bad input (e.g. lines=-5, app="../x") before the tool code runs.

The tools still clamp numbers themselves, because they are also called directly from Python
(e.g. `diagnose` calls `read_app_logs`), where no schema validation happens.
"""
from typing import Annotated

from pydantic import Field

_KEY_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"

AppKey = Annotated[str, Field(
    min_length=1, max_length=40, pattern=_KEY_PATTERN,
    description="Registered app key from list_apps, e.g. 'premiere' or 'cubase'.")]

OptionalAppKey = Annotated[str, Field(
    max_length=40, pattern=r"^([A-Za-z_][A-Za-z0-9_]*)?$",
    description="Registered app key from list_apps, or empty.")]

ConfirmToken = Annotated[str | None, Field(
    description="Token from a previous confirmation_required answer. Leave empty on the first call.")]

LogLines = Annotated[int, Field(ge=1, le=500, description="How many lines to return (1-500).")]

GrepText = Annotated[str, Field(
    max_length=200, description="Optional case-insensitive text filter. Empty = no filter.")]

Hours = Annotated[int, Field(ge=1, le=24 * 14, description="Look back this many hours (1-336).")]

Days = Annotated[int, Field(ge=1, le=365, description="Look back this many days (1-365).")]

MaxWidth = Annotated[int, Field(ge=200, le=3840, description="Max image width in pixels (200-3840).")]

MaxItems = Annotated[int, Field(ge=1, le=500, description="Max number of items to return (1-500).")]

FilePath = Annotated[str, Field(min_length=1, max_length=1000, description="Absolute path to the file.")]

OptionalFilePath = Annotated[str, Field(max_length=1000, description="Absolute path to the file, or empty.")]

#!/usr/bin/env python3
"""Strobes Reports MCP server — generate CTEM reports on Strobes from any MCP host.

Wraps strobes_report.py (the same engine the Streamlit app uses) as MCP tools.

Auth: reports use the internal GraphQL endpoint (/api/graphql/) with JWT auth,
not the public API. Call `report_sign_in` with a JWT token first. The token
expires every few hours; re-sign-in when you get a 401.

Usage:
  python mcp_server.py                     # stdio (Claude Code / Cursor)
  python mcp_server.py --port 8787         # HTTP (remote clients)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Annotated, Any, Optional

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from strobes_report import (
    Strobes, build_custom_data, md_lines, md_table,
    preview_problems, report_problems, scope_problems, engagement_scope,
)

INSTRUCTIONS = """\
Strobes report generation — create CTEM PDF reports on the Strobes platform.

Start with `report_sign_in` (needs a JWT token from the browser). Then:
1. `list_templates` to find the report template
2. `list_engagements_for_asset` to pick the engagement
3. `preview_report` to validate (catches missing fields before PDF generation)
4. `generate_report` to kick off the PDF

The JWT expires every few hours. If a tool returns a 401/403, call
`report_sign_in` again with a fresh token.
"""

RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                     openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                        openWorldHint=True)

mcp = FastMCP("strobes-reports", instructions=INSTRUCTIONS)


# ---------------------------------------------------------------------------
# session
# ---------------------------------------------------------------------------
class Session:
    def __init__(self):
        self.api: Strobes | None = None
        self.base_url: str = ""
        self.org_id: str = ""
        self.user: dict | None = None

    @property
    def connected(self) -> bool:
        return self.api is not None


SESSION = Session()


def _api() -> Strobes:
    if SESSION.api is None:
        raise ToolError("Not signed in. Call `report_sign_in` with a JWT token first.")
    return SESSION.api


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------
@mcp.tool(annotations=WRITE)
def report_sign_in(
    jwt: Annotated[str, "JWT token from the browser (Authorization: JWT ...). Copy from local storage or a Burp capture."],
    base_url: Annotated[str, "Strobes URL, e.g. https://go-mmt.strobes.co"],
    organization_id: Annotated[str, "Organization UUID (from the URL: /organizations/<uuid>/...)"],
) -> dict[str, Any]:
    """Sign in to Strobes for report generation. Validates the token and stores
    the session. Call this before any other report tool."""
    try:
        api = Strobes(base_url, organization_id, jwt=jwt)
        user = api.whoami()
    except PermissionError as e:
        raise ToolError(str(e))
    except Exception as e:
        raise ToolError(f"Could not sign in: {e}")
    SESSION.api = api
    SESSION.base_url = base_url
    SESSION.org_id = organization_id
    SESSION.user = user
    return {
        "signed_in": True,
        "email": user.get("email"),
        "url": base_url,
        "organization_id": organization_id,
    }


@mcp.tool(annotations=RO)
def report_whoami() -> dict[str, Any]:
    """Check the current report session status."""
    if not SESSION.connected:
        return {"signed_in": False, "next_step": "Call report_sign_in with a JWT token."}
    return {
        "signed_in": True,
        "email": (SESSION.user or {}).get("email"),
        "url": SESSION.base_url,
        "organization_id": SESSION.org_id,
    }


# ---------------------------------------------------------------------------
# lookups
# ---------------------------------------------------------------------------
@mcp.tool(annotations=RO)
def list_templates(
    search: Annotated[str, "Search text to filter templates (e.g. 'certin', 'web'). Empty for all."] = "",
) -> dict[str, Any]:
    """List available report templates. Returns template id, name, and custom fields."""
    api = _api()
    try:
        templates = api.search_templates(search)
    except PermissionError as e:
        raise ToolError(str(e))
    return {
        "templates": [
            {"id": t["id"], "name": t["templateName"],
             "custom_fields": t["customFields"], "active": t.get("isActive", True)}
            for t in templates
        ],
        "count": len(templates),
    }


@mcp.tool(annotations=RO)
def get_template(
    name: Annotated[str, "Exact template name."],
) -> dict[str, Any]:
    """Get a specific template by exact name. Returns its id and custom fields."""
    api = _api()
    try:
        tpl = api.find_template(name)
    except (PermissionError, SystemExit) as e:
        raise ToolError(str(e))
    return {
        "id": tpl["id"],
        "name": tpl["templateName"],
        "custom_fields": tpl["customFields"],
        "active": tpl.get("isActive", True),
    }


@mcp.tool(annotations=RO)
def list_engagements_for_asset(
    asset_id: Annotated[int, "Numeric asset ID."],
) -> dict[str, Any]:
    """List active engagements linked to an asset — the same dropdown shown on the
    Strobes asset page. Returns engagement id, name, state, and custom fields."""
    api = _api()
    try:
        asset = api.find_asset(asset_id)
        engs = api.engagements_for_asset(asset_id)
    except (PermissionError, SystemExit) as e:
        raise ToolError(str(e))
    return {
        "asset": {"id": asset["id"], "name": asset["name"]},
        "engagements": [
            {"id": e["id"], "name": e["name"], "state": e.get("state"),
             "fields": e.get("fields")}
            for e in engs
        ],
        "count": len(engs),
    }


@mcp.tool(annotations=RO)
def list_report_engagements(
    search: Annotated[str, "Search text to filter engagements. Empty for all."] = "",
) -> dict[str, Any]:
    """List all active engagements in the organization (for tag-based / network reports
    where there is no specific asset)."""
    api = _api()
    if search:
        try:
            engs = api.find_engagement(search)
            engs = [engs] if engs else []
        except (PermissionError, SystemExit):
            engs = api.list_engagements()
            engs = [e for e in engs if search.lower() in e.get("name", "").lower()]
    else:
        engs = api.list_engagements()
    return {
        "engagements": [
            {"id": e["id"], "name": e["name"], "state": e.get("state"),
             "fields": e.get("fields")}
            for e in engs
        ],
        "count": len(engs),
    }


@mcp.tool(annotations=RO)
def engagement_field_definitions() -> dict[str, Any]:
    """Get the organization's engagement custom field definitions — which fields
    are required by report templates (e.g. test_location, assessment_cycle)."""
    api = _api()
    try:
        defs = api.engagement_field_defs()
    except Exception as e:
        raise ToolError(f"Could not load field definitions: {e}")
    return {
        "fields": [
            {"id": d["id"], "name": d["name"], "slug": d["slug"],
             "required": d.get("isRequired", False)}
            for d in defs
        ],
    }


# ---------------------------------------------------------------------------
# attachments
# ---------------------------------------------------------------------------
@mcp.tool(annotations=WRITE)
def upload_attachment(
    file_path: Annotated[str, "Absolute path to the POC image file (png, jpg, gif, webp)."],
) -> dict[str, Any]:
    """Upload a proof-of-concept image for use in a report. Returns an attachment
    ID to include in the custom_fields for _attachment fields."""
    api = _api()
    p = Path(file_path)
    if not p.exists():
        raise ToolError(f"File not found: {p}")
    if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
        raise ToolError(f"Unsupported file type: {p.suffix}. Use png, jpg, gif, or webp.")
    try:
        att_id = api.upload_attachment(p)
    except PermissionError as e:
        raise ToolError(str(e))
    except Exception as e:
        raise ToolError(f"Upload failed: {e}")
    return {"attachment_id": att_id, "file": p.name}


# ---------------------------------------------------------------------------
# preview & generate
# ---------------------------------------------------------------------------
def _build_search_query(asset_id: int | None, engagement_id: str,
                        findings_query: str | None) -> str:
    if findings_query:
        base = findings_query
    elif asset_id:
        base = f"asset.id = {asset_id}"
    else:
        base = ""
    parts = [p for p in [base, f'is_active in ("true")', f'engagements.id = "{engagement_id}"'] if p]
    return " and ".join(parts)


@mcp.tool(annotations=RO)
def preview_report(
    engagement_id: Annotated[str, "Engagement UUID."],
    template_id: Annotated[int, "Template numeric ID (from list_templates)."],
    report_name: Annotated[str, "Name for the report."],
    custom_fields: Annotated[dict[str, Any], "Custom field values as {field_name: value}. "
        "For _markdown table fields, use {\"headers\": [...], \"rows\": [[...], ...]}. "
        "For _date fields, use MM/DD/YYYY format. "
        "For _attachment fields, use a list of attachment IDs from upload_attachment."],
    asset_id: Annotated[Optional[int], "Asset ID (for asset-based reports)."] = None,
    findings_query: Annotated[Optional[str], "Custom DjangoQL query for findings (overrides asset_id)."] = None,
    save_preview: Annotated[Optional[str], "Save the preview HTML to this file path."] = None,
) -> dict[str, Any]:
    """Preview a report without generating the PDF. Checks for template errors
    and missing/empty data in the rendered report. Always preview before generating."""
    api = _api()
    search_query = _build_search_query(asset_id, engagement_id, findings_query)

    custom_data = {"custom": {}}
    for key, val in custom_fields.items():
        if key.endswith("_markdown") and isinstance(val, dict) and "headers" in val:
            custom_data["custom"][key] = md_table(val)
        elif key.endswith("_markdown"):
            custom_data["custom"][key] = md_lines(str(val))
        elif key.endswith("_attachment"):
            custom_data["custom"][key] = val if isinstance(val, list) else [val]
        else:
            custom_data["custom"][key] = str(val) if val is not None else ""

    try:
        html = api.preview_report(
            search_query=search_query,
            engagement_id=engagement_id,
            template_id=template_id,
            report_name=report_name,
            custom_data=custom_data,
        )
    except PermissionError as e:
        raise ToolError(str(e))
    except Exception as e:
        raise ToolError(f"Preview failed: {e}")

    if save_preview:
        Path(save_preview).write_text(html, encoding="utf-8")

    page_errors = preview_problems(html)
    if page_errors:
        return {
            "status": "error",
            "message": "Template did not render a report",
            "errors": page_errors,
        }

    gaps = report_problems(html)
    scope_gaps = scope_problems(html)
    scope_data = engagement_scope(html)

    if gaps:
        return {
            "status": "incomplete",
            "message": f"Report rendered but has {len(gaps)} missing value(s)",
            "gaps": gaps,
            "scope_gaps": scope_gaps,
            "scope": scope_data,
            "preview_size": len(html),
            **({"saved_to": save_preview} if save_preview else {}),
        }

    return {
        "status": "ok",
        "message": "Preview OK — all fields enriched, ready to generate",
        "scope": scope_data,
        "preview_size": len(html),
        **({"saved_to": save_preview} if save_preview else {}),
    }


@mcp.tool(annotations=WRITE)
def generate_report(
    engagement_id: Annotated[str, "Engagement UUID."],
    template_id: Annotated[int, "Template numeric ID."],
    report_name: Annotated[str, "Name for the report."],
    custom_fields: Annotated[dict[str, Any], "Custom field values (same format as preview_report)."],
    asset_id: Annotated[Optional[int], "Asset ID (for asset-based reports)."] = None,
    findings_query: Annotated[Optional[str], "Custom DjangoQL query for findings."] = None,
    skip_preview: Annotated[bool, "Skip the preview check (not recommended)."] = False,
) -> dict[str, Any]:
    """Generate a PDF report on Strobes. The PDF is built asynchronously on the
    server — download it from the Reports page in the Strobes UI.

    Always run preview_report first to catch missing data. Pass skip_preview=true
    only if you have already verified the preview is clean."""
    api = _api()
    search_query = _build_search_query(asset_id, engagement_id, findings_query)

    custom_data = {"custom": {}}
    for key, val in custom_fields.items():
        if key.endswith("_markdown") and isinstance(val, dict) and "headers" in val:
            custom_data["custom"][key] = md_table(val)
        elif key.endswith("_markdown"):
            custom_data["custom"][key] = md_lines(str(val))
        elif key.endswith("_attachment"):
            custom_data["custom"][key] = val if isinstance(val, list) else [val]
        else:
            custom_data["custom"][key] = str(val) if val is not None else ""

    kw = dict(
        search_query=search_query,
        engagement_id=engagement_id,
        template_id=template_id,
        report_name=report_name,
        custom_data=custom_data,
    )

    if not skip_preview:
        try:
            html = api.preview_report(**kw)
        except PermissionError as e:
            raise ToolError(str(e))
        page_errors = preview_problems(html)
        if page_errors:
            raise ToolError(f"Preview check failed — template errors: {page_errors}. "
                           "Fix the issues or pass skip_preview=true.")
        gaps = report_problems(html)
        if gaps:
            raise ToolError(f"Preview check found {len(gaps)} missing values: "
                           f"{gaps[:5]}{'...' if len(gaps) > 5 else ''}. "
                           "Fix the data or pass skip_preview=true.")

    try:
        result = api.generate_report(**kw)
    except PermissionError as e:
        raise ToolError(str(e))
    except Exception as e:
        raise ToolError(f"Generate failed: {e}")

    return {
        "status": "generating",
        "message": "Report generation started. Download the PDF from the Strobes Reports page.",
        "result": result,
        "report_name": report_name,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Strobes Reports MCP server")
    ap.add_argument("--port", type=int, help="Run as HTTP server on this port (default: stdio)")
    args = ap.parse_args()

    if args.port:
        mcp.run(transport="streamable-http", host="127.0.0.1", port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

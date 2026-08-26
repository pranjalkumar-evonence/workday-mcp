"""
MCP tool definitions for the Workday REST API v1.0 (Common/Foundation
resources: workers, organizations, supervisory organizations, locations,
job profiles, and cost centers).

Every tool here is read-only. Each tool:
  - takes typed, keyword-friendly parameters
  - calls WorkdayClient.get() for the actual HTTP work
  - turns the raw JSON into short, LLM-friendly summary text
  - lets WorkdayAPIError / WorkdayConfigError propagate; FastMCP turns
    those into a clean tool-error result instead of a stack trace

Workday's real deployments span many independently-versioned REST API
families (Common, Staffing, Absence Management, Compensation, Recruiting,
Payroll, ...). This module covers the Common/Foundation v1 resources,
which are the ones present in every tenant and are a representative,
practical read-only slice. See README.md for how to add more resources
following the same pattern.
"""

from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from workday_client import WorkdayClient

DEFAULT_LIMIT = 20
MAX_LIMIT = 100

ClientGetter = Callable[[], WorkdayClient]


def _clamp_limit(limit: int) -> int:
    return max(1, min(limit, MAX_LIMIT))


def _descriptor(value: Any) -> str:
    """Workday reference objects commonly look like {"id": ..., "descriptor": "..."}."""
    if isinstance(value, dict):
        return str(value.get("descriptor") or value.get("id") or value)
    if isinstance(value, list):
        return ", ".join(_descriptor(v) for v in value) if value else "—"
    return str(value) if value is not None else "—"


def _pagination_footer(payload: dict[str, Any], returned: int, offset: int, limit: int) -> str:
    total = payload.get("total")
    if total is None:
        return ""
    seen_through = offset + returned
    if isinstance(total, int) and seen_through < total:
        return (
            f"\n\nShowing {returned} of {total} total results (offset {offset}). "
            f"Call this tool again with offset={seen_through} to get the next page."
        )
    return f"\n\n{returned} of {total} total results returned."


def register_tools(mcp: FastMCP, get_client: ClientGetter) -> None:
    """Register all Workday read tools on the given FastMCP server instance."""

    # ---------------------------------------------------------------- workers

    @mcp.tool()
    async def get_worker(worker_id: str) -> str:
        """
        Get full details for a single Workday worker by their Workday ID
        (WID) or employee/contingent worker ID.

        Args:
            worker_id: The worker's Workday ID (e.g. "21563!benjamin-carter")
                       or employee ID as accepted by the tenant's workers API.
        """
        client = get_client()
        data = await client.get(f"workers/{worker_id}")

        name = data.get("descriptor", "Unknown worker")
        wtype = _descriptor(data.get("workerType"))
        primary_job = data.get("primaryJob") or {}
        business_title = primary_job.get("businessTitle") or primary_job.get("jobTitle") or "—"
        org = _descriptor(primary_job.get("organization")) if isinstance(primary_job, dict) else "—"
        location = _descriptor(data.get("location") or primary_job.get("location") if isinstance(primary_job, dict) else None)
        manager = _descriptor(data.get("manager") or (primary_job.get("manager") if isinstance(primary_job, dict) else None))
        status = "Active" if data.get("isActive", True) else "Inactive"

        lines = [
            f"Worker: {name} ({status})",
            f"Worker ID: {data.get('id', worker_id)}",
            f"Worker type: {wtype}",
            f"Business title: {business_title}",
            f"Organization: {org}",
            f"Location: {location}",
            f"Manager: {manager}",
        ]
        return "\n".join(lines)

    @mcp.tool()
    async def list_workers(search: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
        """
        List/search Workday workers. Returns one page of results.

        Args:
            search: Optional free-text search (matches on worker name/ID).
                    Leave empty to list workers without filtering.
            limit: Max results to return in this page (1-100, default 20).
            offset: Number of results to skip, for pagination (default 0).
        """
        client = get_client()
        limit = _clamp_limit(limit)
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if search:
            params["search"] = search

        payload = await client.get("workers", params=params)
        items = payload.get("data", [])

        if not items:
            return "No workers found matching the given criteria."

        lines = [f"Found workers (showing {len(items)}):"]
        for w in items:
            name = w.get("descriptor", "Unknown")
            wtype = _descriptor(w.get("workerType"))
            lines.append(f"- {name} — ID: {w.get('id', '—')} — Type: {wtype}")

        return "\n".join(lines) + _pagination_footer(payload, len(items), offset, limit)

    # ---------------------------------------------------------- organizations

    @mcp.tool()
    async def get_organization(organization_id: str) -> str:
        """
        Get details for a single Workday organization (e.g. company, cost
        center, region, or other org type) by its Workday ID.

        Args:
            organization_id: The organization's Workday ID.
        """
        client = get_client()
        data = await client.get(f"organizations/{organization_id}")

        lines = [
            f"Organization: {data.get('descriptor', 'Unknown')}",
            f"Organization ID: {data.get('id', organization_id)}",
            f"Type: {_descriptor(data.get('organizationType'))}",
            f"Subtype: {_descriptor(data.get('organizationSubtype'))}",
            f"Active: {'Yes' if data.get('active', True) else 'No'}",
        ]
        if data.get("availableForHire") is not None:
            lines.append(f"Available for hire: {'Yes' if data['availableForHire'] else 'No'}")
        return "\n".join(lines)

    @mcp.tool()
    async def list_organizations(
        organization_type: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0
    ) -> str:
        """
        List Workday organizations, optionally filtered by organization type.

        Args:
            organization_type: Optional Workday organization type ID to
                filter by (e.g. "Company", "Cost_Center", "Region"). Leave
                empty to list all organization types.
            limit: Max results to return in this page (1-100, default 20).
            offset: Number of results to skip, for pagination (default 0).
        """
        client = get_client()
        limit = _clamp_limit(limit)
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if organization_type:
            params["type"] = organization_type

        payload = await client.get("organizations", params=params)
        items = payload.get("data", [])

        if not items:
            return "No organizations found matching the given criteria."

        lines = [f"Found organizations (showing {len(items)}):"]
        for o in items:
            lines.append(
                f"- {o.get('descriptor', 'Unknown')} — ID: {o.get('id', '—')} "
                f"— Type: {_descriptor(o.get('organizationType'))}"
            )

        return "\n".join(lines) + _pagination_footer(payload, len(items), offset, limit)

    # ------------------------------------------------- supervisory organizations

    @mcp.tool()
    async def get_supervisory_organization(supervisory_organization_id: str) -> str:
        """
        Get details for a single Workday supervisory organization (the org
        unit workers report into) by its Workday ID.

        Args:
            supervisory_organization_id: The supervisory organization's Workday ID.
        """
        client = get_client()
        data = await client.get(f"supervisoryOrganizations/{supervisory_organization_id}")

        lines = [
            f"Supervisory Organization: {data.get('descriptor', 'Unknown')}",
            f"ID: {data.get('id', supervisory_organization_id)}",
            f"Manager: {_descriptor(data.get('manager'))}",
            f"Superior org: {_descriptor(data.get('superiorOrganization'))}",
            f"Active: {'Yes' if data.get('active', True) else 'No'}",
        ]
        if "staffingModel" in data:
            lines.append(f"Staffing model: {_descriptor(data.get('staffingModel'))}")
        return "\n".join(lines)

    @mcp.tool()
    async def list_supervisory_organizations(limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
        """
        List Workday supervisory organizations.

        Args:
            limit: Max results to return in this page (1-100, default 20).
            offset: Number of results to skip, for pagination (default 0).
        """
        client = get_client()
        limit = _clamp_limit(limit)
        payload = await client.get("supervisoryOrganizations", params={"limit": limit, "offset": offset})
        items = payload.get("data", [])

        if not items:
            return "No supervisory organizations found."

        lines = [f"Found supervisory organizations (showing {len(items)}):"]
        for o in items:
            lines.append(
                f"- {o.get('descriptor', 'Unknown')} — ID: {o.get('id', '—')} "
                f"— Manager: {_descriptor(o.get('manager'))}"
            )

        return "\n".join(lines) + _pagination_footer(payload, len(items), offset, limit)

    # ------------------------------------------------------------- locations

    @mcp.tool()
    async def get_location(location_id: str) -> str:
        """
        Get details for a single Workday location by its Workday ID.

        Args:
            location_id: The location's Workday ID.
        """
        client = get_client()
        data = await client.get(f"locations/{location_id}")

        address = data.get("address") or {}
        address_line = ", ".join(
            str(part) for part in [
                address.get("addressLine1"),
                address.get("municipality"),
                _descriptor(address.get("countryRegion")) if address.get("countryRegion") else None,
                _descriptor(address.get("country")) if address.get("country") else None,
            ] if part
        ) or "—"

        lines = [
            f"Location: {data.get('descriptor', 'Unknown')}",
            f"ID: {data.get('id', location_id)}",
            f"Type: {_descriptor(data.get('locationType'))}",
            f"Address: {address_line}",
            f"Active: {'Yes' if data.get('active', True) else 'No'}",
        ]
        return "\n".join(lines)

    @mcp.tool()
    async def list_locations(limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
        """
        List Workday locations.

        Args:
            limit: Max results to return in this page (1-100, default 20).
            offset: Number of results to skip, for pagination (default 0).
        """
        client = get_client()
        limit = _clamp_limit(limit)
        payload = await client.get("locations", params={"limit": limit, "offset": offset})
        items = payload.get("data", [])

        if not items:
            return "No locations found."

        lines = [f"Found locations (showing {len(items)}):"]
        for loc in items:
            lines.append(
                f"- {loc.get('descriptor', 'Unknown')} — ID: {loc.get('id', '—')} "
                f"— Type: {_descriptor(loc.get('locationType'))}"
            )

        return "\n".join(lines) + _pagination_footer(payload, len(items), offset, limit)

    # ---------------------------------------------------------- job profiles

    @mcp.tool()
    async def get_job_profile(job_profile_id: str) -> str:
        """
        Get details for a single Workday job profile by its Workday ID.

        Args:
            job_profile_id: The job profile's Workday ID.
        """
        client = get_client()
        data = await client.get(f"jobProfiles/{job_profile_id}")

        lines = [
            f"Job Profile: {data.get('descriptor', 'Unknown')}",
            f"ID: {data.get('id', job_profile_id)}",
            f"Job family: {_descriptor(data.get('jobFamily'))}",
            f"Management level: {_descriptor(data.get('managementLevel'))}",
            f"Active: {'Yes' if data.get('active', True) else 'No'}",
        ]
        return "\n".join(lines)

    @mcp.tool()
    async def list_job_profiles(search: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
        """
        List/search Workday job profiles.

        Args:
            search: Optional free-text search over job profile name.
            limit: Max results to return in this page (1-100, default 20).
            offset: Number of results to skip, for pagination (default 0).
        """
        client = get_client()
        limit = _clamp_limit(limit)
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if search:
            params["search"] = search

        payload = await client.get("jobProfiles", params=params)
        items = payload.get("data", [])

        if not items:
            return "No job profiles found matching the given criteria."

        lines = [f"Found job profiles (showing {len(items)}):"]
        for jp in items:
            lines.append(
                f"- {jp.get('descriptor', 'Unknown')} — ID: {jp.get('id', '—')} "
                f"— Family: {_descriptor(jp.get('jobFamily'))}"
            )

        return "\n".join(lines) + _pagination_footer(payload, len(items), offset, limit)

    # ---------------------------------------------------------- cost centers

    @mcp.tool()
    async def get_cost_center(cost_center_id: str) -> str:
        """
        Get details for a single Workday cost center by its Workday ID.

        Args:
            cost_center_id: The cost center's Workday ID.
        """
        client = get_client()
        data = await client.get(f"costCenters/{cost_center_id}")

        lines = [
            f"Cost Center: {data.get('descriptor', 'Unknown')}",
            f"ID: {data.get('id', cost_center_id)}",
            f"Manager: {_descriptor(data.get('manager'))}",
            f"Active: {'Yes' if data.get('active', True) else 'No'}",
        ]
        return "\n".join(lines)

    @mcp.tool()
    async def list_cost_centers(limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
        """
        List Workday cost centers.

        Args:
            limit: Max results to return in this page (1-100, default 20).
            offset: Number of results to skip, for pagination (default 0).
        """
        client = get_client()
        limit = _clamp_limit(limit)
        payload = await client.get("costCenters", params={"limit": limit, "offset": offset})
        items = payload.get("data", [])

        if not items:
            return "No cost centers found."

        lines = [f"Found cost centers (showing {len(items)}):"]
        for cc in items:
            lines.append(f"- {cc.get('descriptor', 'Unknown')} — ID: {cc.get('id', '—')}")

        return "\n".join(lines) + _pagination_footer(payload, len(items), offset, limit)

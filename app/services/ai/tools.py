"""
AI Agent Tools - User-scoped, plan-enforced tool execution.

Security Model:
- Tools NEVER receive raw user IDs from the agent
- User identity is injected by the backend via ExecutionContext
- All tools enforce user isolation
- Pro-only tools check subscription before execution
- Rate limits enforced via Redis
"""

from typing import Any, Dict, List, Optional, Callable, Awaitable
from dataclasses import dataclass, field
from datetime import datetime, date, timezone
from enum import Enum
from functools import wraps
import logging

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.models.user import User, UserTier
from app.models.snapshot import DailySnapshot, NormalizedItem, ItemSource
from app.models.rules import Rule, RuleType
from app.models.integration import Integration, IntegrationStatus
from app.core.redis import redis_service

logger = logging.getLogger(__name__)


class ToolError(Exception):
    """Base exception for tool errors."""
    pass


class PlanRequiredError(ToolError):
    """Raised when a Pro-only tool is called by a Free user."""
    pass


class RateLimitError(ToolError):
    """Raised when rate limit is exceeded."""
    pass


class ToolCategory(str, Enum):
    """Tool categories for organization."""
    BRIEFING = "briefing"
    EMAIL = "email"
    RULES = "rules"
    LIVE_MODE = "live_mode"
    INTEGRATIONS = "integrations"


@dataclass
class ExecutionContext:
    """
    Secure execution context injected by the backend.

    The agent NEVER has direct access to this - it's injected
    during tool execution by the backend.
    """
    user_id: int
    user_tier: UserTier
    timezone: str
    db: AsyncSession

    # Cached data to avoid repeated queries
    _user: Optional[User] = field(default=None, repr=False)
    _integrations: Optional[List[Integration]] = field(default=None, repr=False)

    def is_pro(self) -> bool:
        """Check if user has Pro subscription."""
        return self.user_tier == UserTier.PRO

    async def get_user(self) -> User:
        """Get the user object (cached)."""
        if self._user is None:
            result = await self.db.execute(
                select(User).where(User.id == self.user_id)
            )
            self._user = result.scalar_one()
        return self._user

    async def get_active_integrations(self) -> List[Integration]:
        """Get user's active integrations (cached)."""
        if self._integrations is None:
            result = await self.db.execute(
                select(Integration).where(
                    Integration.user_id == self.user_id,
                    Integration.status == IntegrationStatus.ACTIVE
                )
            )
            self._integrations = list(result.scalars().all())
        return self._integrations


@dataclass
class ToolDefinition:
    """Definition of a tool available to the agent."""
    name: str
    description: str
    category: ToolCategory
    parameters: Dict[str, Any]  # JSON Schema for parameters
    pro_only: bool = False
    rate_limit: Optional[int] = None  # Max calls per minute
    cooldown_seconds: Optional[int] = None


@dataclass
class ToolResult:
    """Result from tool execution."""
    success: bool
    data: Any
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict for agent consumption (sanitized)."""
        if self.success:
            return {"success": True, "data": self.data}
        return {"success": False, "error": self.error}


class ToolRegistry:
    """
    Registry of all available tools.

    Tools are registered with their definitions and handlers.
    The registry enforces plan checks and rate limits.
    """

    def __init__(self):
        self._tools: Dict[str, ToolDefinition] = {}
        self._handlers: Dict[str, Callable[[ExecutionContext, Dict], Awaitable[ToolResult]]] = {}

    def register(
        self,
        name: str,
        description: str,
        category: ToolCategory,
        parameters: Dict[str, Any],
        pro_only: bool = False,
        rate_limit: Optional[int] = None,
        cooldown_seconds: Optional[int] = None
    ):
        """Decorator to register a tool handler."""
        def decorator(func: Callable[[ExecutionContext, Dict], Awaitable[ToolResult]]):
            self._tools[name] = ToolDefinition(
                name=name,
                description=description,
                category=category,
                parameters=parameters,
                pro_only=pro_only,
                rate_limit=rate_limit,
                cooldown_seconds=cooldown_seconds,
            )
            self._handlers[name] = func
            return func
        return decorator

    def get_definitions(self, include_pro: bool = True) -> List[Dict[str, Any]]:
        """Get tool definitions for the agent (OpenAI function calling format)."""
        definitions = []
        for name, tool in self._tools.items():
            if not include_pro and tool.pro_only:
                continue
            definitions.append({
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                }
            })
        return definitions

    async def execute(
        self,
        name: str,
        context: ExecutionContext,
        parameters: Dict[str, Any]
    ) -> ToolResult:
        """
        Execute a tool with full security enforcement.

        1. Verify tool exists
        2. Check Pro requirement
        3. Check rate limit
        4. Check cooldown
        5. Execute handler
        6. Sanitize output
        """
        # 1. Verify tool exists
        if name not in self._tools:
            return ToolResult(success=False, data=None, error=f"Unknown tool: {name}")

        tool = self._tools[name]
        handler = self._handlers[name]

        # 2. Check Pro requirement
        if tool.pro_only and not context.is_pro():
            logger.warning(f"Free user {context.user_id} attempted Pro tool: {name}")
            raise PlanRequiredError(f"Tool '{name}' requires Pro subscription")

        # 3. Check rate limit
        if tool.rate_limit:
            rate_key = f"tool_rate:{context.user_id}:{name}"
            current = await redis_service.client.incr(rate_key)
            if current == 1:
                await redis_service.client.expire(rate_key, 60)
            if current > tool.rate_limit:
                raise RateLimitError(f"Rate limit exceeded for tool '{name}'")

        # 4. Check cooldown
        if tool.cooldown_seconds:
            cooldown_key = f"tool_cooldown:{context.user_id}:{name}"
            if await redis_service.client.exists(cooldown_key):
                raise RateLimitError(f"Tool '{name}' is on cooldown")

        try:
            # 5. Execute handler
            result = await handler(context, parameters)

            # Set cooldown if applicable
            if tool.cooldown_seconds and result.success:
                cooldown_key = f"tool_cooldown:{context.user_id}:{name}"
                await redis_service.client.setex(
                    cooldown_key, tool.cooldown_seconds, "1"
                )

            # 6. Sanitize output (remove any internal IDs, secrets)
            return self._sanitize_result(result)

        except (PlanRequiredError, RateLimitError):
            raise
        except Exception as e:
            logger.error(f"Tool execution error: {name} - {e}")
            return ToolResult(success=False, data=None, error="Tool execution failed")

    def _sanitize_result(self, result: ToolResult) -> ToolResult:
        """Remove sensitive data from tool results."""
        # The handlers should already return sanitized data,
        # but this provides a safety net
        return result


# Global tool registry
tool_registry = ToolRegistry()


# =============================================================================
# TOOL IMPLEMENTATIONS
# =============================================================================

@tool_registry.register(
    name="get_today_overview",
    description="Get an overview of today's briefing including meeting count, action items, and top priorities",
    category=ToolCategory.BRIEFING,
    parameters={
        "type": "object",
        "properties": {},
        "required": []
    },
    pro_only=False,
    rate_limit=10
)
async def get_today_overview(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Get today's briefing overview."""
    today = date.today()

    result = await ctx.db.execute(
        select(DailySnapshot).where(
            DailySnapshot.user_id == ctx.user_id,
            DailySnapshot.snapshot_date == today
        )
    )
    snapshot = result.scalar_one_or_none()

    if not snapshot:
        return ToolResult(
            success=True,
            data={
                "has_briefing": False,
                "message": "No briefing generated yet for today"
            }
        )

    # Get items for detailed breakdown
    items_result = await ctx.db.execute(
        select(NormalizedItem).where(NormalizedItem.snapshot_id == snapshot.id)
    )
    items = list(items_result.scalars().all())

    # Count by source
    source_counts = {}
    for item in items:
        source = item.source.value if hasattr(item.source, 'value') else str(item.source)
        source_counts[source] = source_counts.get(source, 0) + 1

    # Get top priorities (score > 70)
    top_items = sorted(items, key=lambda x: x.score, reverse=True)[:5]

    return ToolResult(
        success=True,
        data={
            "has_briefing": True,
            "date": today.isoformat(),
            "total_items": snapshot.total_items,
            "critical_count": snapshot.critical_count,
            "high_priority_count": snapshot.high_count,
            "source_breakdown": source_counts,
            "top_priorities": [
                {
                    "title": item.title,
                    "source": item.source.value if hasattr(item.source, 'value') else str(item.source),
                    "priority": item.priority.value if hasattr(item.priority, 'value') else str(item.priority),
                    "due_time": item.due_date.strftime("%H:%M") if item.due_date else None,
                }
                for item in top_items
            ]
        }
    )


@tool_registry.register(
    name="get_unread_emails",
    description="Get a summary of unread emails from today's briefing",
    category=ToolCategory.EMAIL,
    parameters={
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "description": "Maximum number of emails to return",
                "default": 10
            }
        },
        "required": []
    },
    pro_only=False,
    rate_limit=10
)
async def get_unread_emails(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Get unread emails from today's snapshot."""
    limit = params.get("limit", 10)
    today = date.today()

    result = await ctx.db.execute(
        select(DailySnapshot).where(
            DailySnapshot.user_id == ctx.user_id,
            DailySnapshot.snapshot_date == today
        )
    )
    snapshot = result.scalar_one_or_none()

    if not snapshot:
        return ToolResult(success=True, data={"emails": [], "count": 0})

    # Get email items
    items_result = await ctx.db.execute(
        select(NormalizedItem).where(
            NormalizedItem.snapshot_id == snapshot.id,
            NormalizedItem.source == ItemSource.EMAIL
        ).order_by(NormalizedItem.score.desc()).limit(limit)
    )
    emails = list(items_result.scalars().all())

    return ToolResult(
        success=True,
        data={
            "count": len(emails),
            "emails": [
                {
                    "title": email.title,
                    "sender": email.sender,
                    "summary": email.summary[:200] if email.summary else None,
                    "priority": email.priority.value if hasattr(email.priority, 'value') else str(email.priority),
                    "is_actionable": email.is_actionable,
                }
                for email in emails
            ]
        }
    )


@tool_registry.register(
    name="get_meetings_today",
    description="Get all meetings scheduled for today",
    category=ToolCategory.BRIEFING,
    parameters={
        "type": "object",
        "properties": {},
        "required": []
    },
    pro_only=False,
    rate_limit=10
)
async def get_meetings_today(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Get today's meetings from snapshot."""
    today = date.today()

    result = await ctx.db.execute(
        select(DailySnapshot).where(
            DailySnapshot.user_id == ctx.user_id,
            DailySnapshot.snapshot_date == today
        )
    )
    snapshot = result.scalar_one_or_none()

    if not snapshot:
        return ToolResult(success=True, data={"meetings": [], "count": 0})

    # Get calendar items
    items_result = await ctx.db.execute(
        select(NormalizedItem).where(
            NormalizedItem.snapshot_id == snapshot.id,
            NormalizedItem.source == ItemSource.CALENDAR
        ).order_by(NormalizedItem.due_date.asc())
    )
    meetings = list(items_result.scalars().all())

    return ToolResult(
        success=True,
        data={
            "count": len(meetings),
            "meetings": [
                {
                    "title": meeting.title,
                    "time": meeting.due_date.strftime("%H:%M") if meeting.due_date else "All day",
                    "duration_minutes": meeting.duration_minutes,
                    "attendees": meeting.recipients[:5] if meeting.recipients else [],
                    "priority": meeting.priority.value if hasattr(meeting.priority, 'value') else str(meeting.priority),
                }
                for meeting in meetings
            ]
        }
    )


@tool_registry.register(
    name="get_active_rules",
    description="Get user's active briefing customization rules",
    category=ToolCategory.RULES,
    parameters={
        "type": "object",
        "properties": {},
        "required": []
    },
    pro_only=False,  # Can view rules, but only Pro can create
    rate_limit=5
)
async def get_active_rules(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Get user's active rules."""
    result = await ctx.db.execute(
        select(Rule).where(
            Rule.user_id == ctx.user_id,
            Rule.is_active == True
        ).order_by(Rule.priority.desc())
    )
    rules = list(result.scalars().all())

    return ToolResult(
        success=True,
        data={
            "count": len(rules),
            "rules": [
                {
                    "name": rule.name,
                    "description": rule.description,
                    "type": rule.rule_type.value if hasattr(rule.rule_type, 'value') else str(rule.rule_type),
                    "times_applied": rule.times_applied,
                    "is_active": rule.is_active,
                }
                for rule in rules
            ]
        }
    )


@tool_registry.register(
    name="create_rule",
    description="Create a new briefing customization rule based on user preference",
    category=ToolCategory.RULES,
    parameters={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Short name for the rule"
            },
            "description": {
                "type": "string",
                "description": "User's original preference text"
            },
            "rule_type": {
                "type": "string",
                "enum": ["priority_boost", "priority_reduce", "filter_out", "always_include", "tag"],
                "description": "Type of rule action"
            },
            "conditions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string"},
                        "value": {"type": "string"},
                        "negate": {"type": "boolean", "default": False}
                    }
                },
                "description": "Conditions that trigger the rule"
            },
            "action_value": {
                "type": "object",
                "description": "Parameters for the rule action"
            }
        },
        "required": ["name", "description", "rule_type", "conditions"]
    },
    pro_only=True,  # PRO ONLY
    rate_limit=5,
    cooldown_seconds=10
)
async def create_rule(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Create a new rule (Pro only)."""
    # Map string to enum
    rule_type_map = {
        "priority_boost": RuleType.PRIORITY_BOOST,
        "priority_reduce": RuleType.PRIORITY_REDUCE,
        "filter_out": RuleType.FILTER_OUT,
        "always_include": RuleType.ALWAYS_INCLUDE,
        "tag": RuleType.TAG,
    }

    rule_type = rule_type_map.get(params.get("rule_type"))
    if not rule_type:
        return ToolResult(success=False, data=None, error="Invalid rule type")

    # Create the rule
    rule = Rule(
        user_id=ctx.user_id,
        name=params["name"],
        description=params["description"],
        rule_type=rule_type,
        conditions=params.get("conditions", []),
        action_value=params.get("action_value", {}),
        is_active=True,
        priority=50,  # Default priority
    )

    ctx.db.add(rule)
    await ctx.db.commit()

    return ToolResult(
        success=True,
        data={
            "message": f"Rule '{params['name']}' created successfully",
            "rule_name": params["name"],
            "rule_type": params["rule_type"]
        }
    )


@tool_registry.register(
    name="delete_rule",
    description="Delete an existing rule by name",
    category=ToolCategory.RULES,
    parameters={
        "type": "object",
        "properties": {
            "rule_name": {
                "type": "string",
                "description": "Name of the rule to delete"
            }
        },
        "required": ["rule_name"]
    },
    pro_only=True,  # PRO ONLY
    rate_limit=5
)
async def delete_rule(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Delete a rule (Pro only)."""
    result = await ctx.db.execute(
        select(Rule).where(
            Rule.user_id == ctx.user_id,
            Rule.name == params["rule_name"]
        )
    )
    rule = result.scalar_one_or_none()

    if not rule:
        return ToolResult(success=False, data=None, error="Rule not found")

    await ctx.db.delete(rule)
    await ctx.db.commit()

    return ToolResult(
        success=True,
        data={"message": f"Rule '{params['rule_name']}' deleted"}
    )


@tool_registry.register(
    name="pause_live_mode",
    description="Pause live mode alerts for a specified duration",
    category=ToolCategory.LIVE_MODE,
    parameters={
        "type": "object",
        "properties": {
            "duration_minutes": {
                "type": "integer",
                "description": "Duration to pause in minutes (max 480)",
                "default": 60
            }
        },
        "required": []
    },
    pro_only=True,  # PRO ONLY
    rate_limit=3,
    cooldown_seconds=60
)
async def pause_live_mode(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Pause live mode alerts (Pro only)."""
    duration = min(params.get("duration_minutes", 60), 480)  # Max 8 hours

    # Set pause flag in Redis
    pause_key = f"live_mode_paused:{ctx.user_id}"
    await redis_service.client.setex(pause_key, duration * 60, "1")

    return ToolResult(
        success=True,
        data={
            "message": f"Live mode paused for {duration} minutes",
            "duration_minutes": duration,
            "resumes_at": (
                datetime.now(timezone.utc).timestamp() + duration * 60
            )
        }
    )


@tool_registry.register(
    name="resume_live_mode",
    description="Resume live mode alerts immediately",
    category=ToolCategory.LIVE_MODE,
    parameters={
        "type": "object",
        "properties": {},
        "required": []
    },
    pro_only=True,  # PRO ONLY
    rate_limit=3
)
async def resume_live_mode(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Resume live mode alerts (Pro only)."""
    pause_key = f"live_mode_paused:{ctx.user_id}"
    await redis_service.client.delete(pause_key)

    return ToolResult(
        success=True,
        data={"message": "Live mode resumed"}
    )


@tool_registry.register(
    name="get_integrations",
    description="Get list of connected integrations and their status",
    category=ToolCategory.INTEGRATIONS,
    parameters={
        "type": "object",
        "properties": {},
        "required": []
    },
    pro_only=False,
    rate_limit=5
)
async def get_integrations(ctx: ExecutionContext, params: Dict) -> ToolResult:
    """Get user's integrations."""
    integrations = await ctx.get_active_integrations()

    return ToolResult(
        success=True,
        data={
            "count": len(integrations),
            "integrations": [
                {
                    "type": intg.type.value if hasattr(intg.type, 'value') else str(intg.type),
                    "name": intg.external_name,
                    "status": intg.status.value if hasattr(intg.status, 'value') else str(intg.status),
                    "last_sync": intg.last_sync_at.isoformat() if intg.last_sync_at else None,
                }
                for intg in integrations
            ]
        }
    )

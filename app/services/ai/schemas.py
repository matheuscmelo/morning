from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from datetime import datetime
from enum import Enum


class ItemSummary(BaseModel):
    """Summary of a single item for briefing."""
    id: str
    source: str
    title: str
    summary: str
    priority: str
    action: Optional[str] = None
    due_time: Optional[str] = None
    url: Optional[str] = None


class BriefingSection(BaseModel):
    """A section of the briefing."""
    title: str
    emoji: str = ""
    items: List[ItemSummary]
    insights: Optional[str] = None


class BriefingInput(BaseModel):
    """Input schema for briefing generation."""
    user_name: Optional[str] = None
    timezone: str = "UTC"
    date: str  # YYYY-MM-DD
    items: List[Dict[str, Any]]  # Normalized items
    rules: List[Dict[str, Any]] = Field(default_factory=list)
    preferences: Dict[str, Any] = Field(default_factory=dict)
    previous_briefing_feedback: Optional[str] = None


class BriefingOutput(BaseModel):
    """Output schema for briefing generation."""
    greeting: str
    summary: str  # One-line overview
    sections: List[BriefingSection]
    top_priority: Optional[ItemSummary] = None
    meeting_count: int = 0
    action_items_count: int = 0
    warnings: List[str] = Field(default_factory=list)  # Calendar conflicts, overdue items, etc.
    closing: str


class ChatInput(BaseModel):
    """Input schema for chat interaction."""
    user_message: str
    conversation_history: List[Dict[str, str]] = Field(default_factory=list)
    daily_snapshot: Optional[Dict[str, Any]] = None
    user_rules: List[Dict[str, Any]] = Field(default_factory=list)
    user_preferences: Dict[str, Any] = Field(default_factory=dict)


class ChatOutput(BaseModel):
    """Output schema for chat response."""
    response: str
    action_taken: Optional[str] = None  # e.g., "filtered_items", "explained_priority"
    items_referenced: List[str] = Field(default_factory=list)  # IDs of items discussed
    suggested_rule: Optional[Dict[str, Any]] = None  # If user expressed a preference
    follow_up_questions: List[str] = Field(default_factory=list)


class ExtractedCondition(BaseModel):
    """A condition extracted from natural language."""
    type: str  # e.g., "sender_equals", "channel_equals"
    value: str
    negate: bool = False


class ExtractedRule(BaseModel):
    """A rule extracted from natural language."""
    name: str
    description: str  # Original text
    conditions: List[ExtractedCondition]
    rule_type: str  # "priority_boost", "filter_out", etc.
    action_value: Optional[Dict[str, Any]] = None
    confidence: float = Field(ge=0.0, le=1.0)


class RuleExtractionInput(BaseModel):
    """Input schema for rule extraction."""
    user_message: str
    existing_rules: List[Dict[str, Any]] = Field(default_factory=list)
    available_integrations: List[str] = Field(default_factory=list)


class RuleExtractionOutput(BaseModel):
    """Output schema for rule extraction."""
    understood: bool
    rules: List[ExtractedRule] = Field(default_factory=list)
    clarification_needed: Optional[str] = None
    confirmation_message: str


class LiveAlertInput(BaseModel):
    """Input for live mode alert generation."""
    event_type: str  # "meeting_soon", "deadline", "high_priority_email", etc.
    item: Dict[str, Any]
    user_context: Dict[str, Any] = Field(default_factory=dict)


class LiveAlertOutput(BaseModel):
    """Output for live mode alert."""
    should_alert: bool
    message: str
    urgency: str = "normal"  # low, normal, high
    action_suggestion: Optional[str] = None

"""
AI Agent service - provider-agnostic LLM interface.

Supports multiple LLM providers through a unified interface.

Security Model:
- Agent NEVER receives user IDs directly
- Tool execution context is injected by the backend
- All tool calls are user-scoped and plan-enforced
"""

import json
import logging
from typing import Optional, Dict, Any, List
from abc import ABC, abstractmethod
import httpx

from app.core.config import settings
from app.services.ai.schemas import (
    BriefingInput, BriefingOutput,
    ChatInput, ChatOutput,
    RuleExtractionInput, RuleExtractionOutput,
    LiveAlertInput, LiveAlertOutput,
)
from app.services.ai.prompts import (
    SYSTEM_PROMPT,
    BRIEFING_PROMPT,
    CHAT_PROMPT,
    RULE_EXTRACTION_PROMPT,
    LIVE_ALERT_PROMPT,
)

logger = logging.getLogger(__name__)


class LLMProvider(ABC):
    """Abstract base class for LLM providers."""

    @abstractmethod
    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 2000,
        temperature: float = 0.7,
    ) -> str:
        """Generate a completion."""
        pass


class OpenAIProvider(LLMProvider):
    """OpenAI API provider."""

    def __init__(self, api_key: str, model: str = "gpt-4o"):
        self.api_key = api_key
        self.model = model
        self.base_url = "https://api.openai.com/v1"

    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 2000,
        temperature: float = 0.7,
    ) -> str:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "response_format": {"type": "json_object"},
                },
                timeout=60.0,
            )
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]["content"]

    async def chat_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 2000,
        temperature: float = 0.7,
    ) -> Dict[str, Any]:
        """
        Chat completion with tool calling support.

        Returns the full message object including any tool calls.
        """
        async with httpx.AsyncClient() as client:
            request_body = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    *messages,
                ],
                "max_tokens": max_tokens,
                "temperature": temperature,
            }

            if tools:
                request_body["tools"] = tools
                request_body["tool_choice"] = "auto"

            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=request_body,
                timeout=60.0,
            )
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]


class AnthropicProvider(LLMProvider):
    """Anthropic Claude API provider."""

    def __init__(self, api_key: str, model: str = "claude-sonnet-4-20250514"):
        self.api_key = api_key
        self.model = model
        self.base_url = "https://api.anthropic.com/v1"

    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 2000,
        temperature: float = 0.7,
    ) -> str:
        # Append JSON instruction to prompt
        json_instruction = "\n\nRespond with valid JSON only. No other text."
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{self.base_url}/messages",
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "max_tokens": max_tokens,
                    "system": system_prompt,
                    "messages": [
                        {"role": "user", "content": user_prompt + json_instruction},
                    ],
                },
                timeout=60.0,
            )
            response.raise_for_status()
            data = response.json()
            return data["content"][0]["text"]


def get_llm_provider() -> LLMProvider:
    """Factory function to get the configured LLM provider."""
    provider = settings.LLM_PROVIDER.lower()
    api_key = settings.LLM_API_KEY
    model = settings.LLM_MODEL

    if provider == "openai":
        return OpenAIProvider(api_key, model)
    elif provider == "anthropic":
        return AnthropicProvider(api_key, model)
    else:
        raise ValueError(f"Unknown LLM provider: {provider}")


class AIAgent:
    """
    AI Agent for Morning Tea.

    Handles all LLM interactions with structured input/output.
    Stateless per request - all state must be passed in.
    """

    def __init__(self, provider: Optional[LLMProvider] = None):
        self.provider = provider or get_llm_provider()

    async def generate_briefing(self, input_data: BriefingInput) -> BriefingOutput:
        """Generate a daily briefing from normalized items."""
        # Prepare items JSON (limit to prevent token overflow)
        items_for_prompt = input_data.items[:30]  # Limit items
        items_json = json.dumps(items_for_prompt, indent=2, default=str)

        # Get unique sources
        sources = list(set(item.get("source", "unknown") for item in input_data.items))

        # Build prompt
        prompt = BRIEFING_PROMPT.format(
            date=input_data.date,
            timezone=input_data.timezone,
            item_count=len(input_data.items),
            sources=", ".join(sources),
            preferences=json.dumps(input_data.preferences),
            items_json=items_json,
        )

        # Get completion
        response_text = await self.provider.complete(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=prompt,
            max_tokens=3000,
            temperature=0.7,
        )

        # Parse response
        try:
            response_data = json.loads(response_text)
            return BriefingOutput(**response_data)
        except (json.JSONDecodeError, ValueError) as e:
            # Fallback response
            return BriefingOutput(
                greeting=f"Good morning! Here's your briefing for {input_data.date}",
                summary=f"You have {len(input_data.items)} items to review today.",
                sections=[],
                meeting_count=0,
                action_items_count=0,
                warnings=["Unable to generate full briefing - showing raw items"],
                closing="Have a productive day!",
            )

    async def process_chat(self, input_data: ChatInput) -> ChatOutput:
        """Process a chat message and generate a response."""
        # Build history string
        history_str = "\n".join(
            f"{msg['role'].upper()}: {msg['content']}"
            for msg in input_data.conversation_history[-10:]  # Last 10 messages
        )

        # Prepare snapshot
        snapshot_json = json.dumps(input_data.daily_snapshot or {}, indent=2, default=str)
        rules_json = json.dumps(input_data.user_rules, indent=2, default=str)

        prompt = CHAT_PROMPT.format(
            item_count=len(input_data.daily_snapshot.get("items", [])) if input_data.daily_snapshot else 0,
            rule_count=len(input_data.user_rules),
            snapshot_json=snapshot_json[:5000],  # Limit size
            rules_json=rules_json,
            history=history_str or "No previous messages",
            user_message=input_data.user_message,
        )

        response_text = await self.provider.complete(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=prompt,
            max_tokens=1000,
            temperature=0.7,
        )

        try:
            response_data = json.loads(response_text)
            return ChatOutput(**response_data)
        except (json.JSONDecodeError, ValueError):
            return ChatOutput(
                response="I'm having trouble processing your request. Could you try rephrasing?",
                action_taken=None,
                items_referenced=[],
            )

    async def extract_rules(self, input_data: RuleExtractionInput) -> RuleExtractionOutput:
        """Extract structured rules from natural language."""
        prompt = RULE_EXTRACTION_PROMPT.format(
            user_message=input_data.user_message,
            existing_rules=json.dumps(input_data.existing_rules, indent=2, default=str),
            integrations=", ".join(input_data.available_integrations),
        )

        response_text = await self.provider.complete(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=prompt,
            max_tokens=1500,
            temperature=0.3,  # Lower temperature for more consistent extraction
        )

        try:
            response_data = json.loads(response_text)
            return RuleExtractionOutput(**response_data)
        except (json.JSONDecodeError, ValueError):
            return RuleExtractionOutput(
                understood=False,
                rules=[],
                clarification_needed="I couldn't understand that preference. Could you rephrase it?",
                confirmation_message="",
            )

    async def generate_live_alert(self, input_data: LiveAlertInput) -> LiveAlertOutput:
        """Generate a live mode alert message."""
        prompt = LIVE_ALERT_PROMPT.format(
            event_type=input_data.event_type,
            item_json=json.dumps(input_data.item, indent=2, default=str),
            current_time=input_data.user_context.get("current_time", "unknown"),
            recent_alerts=input_data.user_context.get("recent_alerts", 0),
            user_rules=json.dumps(input_data.user_context.get("rules", []), default=str),
        )

        response_text = await self.provider.complete(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=prompt,
            max_tokens=500,
            temperature=0.5,
        )

        try:
            response_data = json.loads(response_text)
            return LiveAlertOutput(**response_data)
        except (json.JSONDecodeError, ValueError):
            return LiveAlertOutput(
                should_alert=False,
                message="",
                urgency="normal",
            )


    async def chat_with_tools(
        self,
        user_message: str,
        conversation_history: List[Dict[str, str]],
        execution_context: Any,  # ExecutionContext from tools.py
        max_tool_calls: int = 5,
    ) -> str:
        """
        Process a chat message with tool access.

        The agent can call tools to get information. Tool execution
        is handled by the backend with proper user scoping.

        Args:
            user_message: The user's message
            conversation_history: Previous messages in the conversation
            execution_context: Backend-injected ExecutionContext for tool calls
            max_tool_calls: Maximum number of tool calls allowed in one turn

        Returns:
            The agent's final response text
        """
        from app.services.ai.tools import tool_registry, PlanRequiredError, RateLimitError

        # Build messages for the API
        messages = []
        for msg in conversation_history[-10:]:
            messages.append({
                "role": msg.get("role", "user"),
                "content": msg.get("content", "")
            })
        messages.append({"role": "user", "content": user_message})

        # Get available tools based on user's plan
        is_pro = execution_context.is_pro()
        tools = tool_registry.get_definitions(include_pro=is_pro)

        # System prompt for chat with tools
        chat_system_prompt = f"""{SYSTEM_PROMPT}

You have access to tools to help answer the user's questions about their day.
Use tools when you need specific information. Be concise and helpful.
If asked about Pro features and the user is not Pro, politely explain they need to upgrade.

User's plan: {"Pro" if is_pro else "Free"}
"""

        tool_calls_made = 0

        while tool_calls_made < max_tool_calls:
            # Get response from model
            if isinstance(self.provider, OpenAIProvider):
                response = await self.provider.chat_with_tools(
                    system_prompt=chat_system_prompt,
                    messages=messages,
                    tools=tools,
                    max_tokens=1000,
                    temperature=0.7,
                )

                # Check if there are tool calls
                tool_calls = response.get("tool_calls", [])

                if not tool_calls:
                    # No tool calls - return the response
                    return response.get("content", "I'm not sure how to help with that.")

                # Process tool calls
                messages.append(response)  # Add assistant message with tool calls

                for tool_call in tool_calls:
                    tool_name = tool_call["function"]["name"]
                    try:
                        tool_args = json.loads(tool_call["function"]["arguments"])
                    except json.JSONDecodeError:
                        tool_args = {}

                    logger.info(f"Tool call: {tool_name} with args: {tool_args}")

                    try:
                        # Execute tool with backend-injected context
                        result = await tool_registry.execute(
                            name=tool_name,
                            context=execution_context,
                            parameters=tool_args,
                        )
                        tool_result = json.dumps(result.to_dict())
                    except PlanRequiredError:
                        tool_result = json.dumps({
                            "success": False,
                            "error": "This feature requires a Pro subscription. Upgrade to unlock it!"
                        })
                    except RateLimitError as e:
                        tool_result = json.dumps({
                            "success": False,
                            "error": str(e)
                        })
                    except Exception as e:
                        logger.error(f"Tool execution error: {e}")
                        tool_result = json.dumps({
                            "success": False,
                            "error": "Tool execution failed"
                        })

                    # Add tool result to messages
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "content": tool_result,
                    })

                    tool_calls_made += 1

            else:
                # Fallback for non-OpenAI providers (no tool support)
                response_text = await self.provider.complete(
                    system_prompt=chat_system_prompt,
                    user_prompt=user_message,
                    max_tokens=1000,
                    temperature=0.7,
                )
                return response_text

        # Max tool calls reached - get final response
        if isinstance(self.provider, OpenAIProvider):
            final_response = await self.provider.chat_with_tools(
                system_prompt=chat_system_prompt,
                messages=messages,
                tools=[],  # No more tools
                max_tokens=1000,
                temperature=0.7,
            )
            return final_response.get("content", "I've gathered the information you need.")

        return "I've processed your request."


# Singleton instance
ai_agent = AIAgent()

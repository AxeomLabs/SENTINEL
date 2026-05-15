"""
SENTINEL Agent Base -- Shared agent infrastructure.
All agents inherit from this base for consistent LLM calls, error handling, and tracing.
Uses Groq API (OpenAI-compatible) for blazing fast inference.
"""
from __future__ import annotations
import time
import json
import traceback
from datetime import datetime
from typing import Any

from groq import AsyncGroq

from config import GROQ_API_KEY, AGENT_MODEL, MAX_RETRY_PER_AGENT
from models import AgentEvent, AgentName, EventType
from state import state
from logging_config import get_logger
from omium_tracing import checkpoint as omium_checkpoint


class AgentBase:
    """Base class for all SENTINEL agents."""

    def __init__(self, name: AgentName):
        self.name = name
        self.logger = get_logger(f"agent.{name.value}")
        self.client = AsyncGroq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None
        self.model = AGENT_MODEL

    async def emit(self, incident_id: str, event_type: EventType, message: str, **kwargs):
        """Emit a structured event to the state manager."""
        event = AgentEvent(
            incident_id=incident_id,
            agent=self.name,
            event_type=event_type,
            message=message,
            **kwargs,
        )
        await state.emit_event(event)
        # Omium checkpoint at every agent event
        omium_checkpoint(f"{self.name.value}.{event_type.value}", {
            "incident_id": incident_id,
            "agent": self.name.value,
            "message": message[:200],
        })

    def _convert_tools_to_openai(self, tools: list[dict]) -> list[dict]:
        """Convert Anthropic-style tool definitions to OpenAI/Groq format."""
        openai_tools = []
        for tool in tools:
            openai_tools.append({
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema", {}),
                }
            })
        return openai_tools

    def _convert_tool_choice(self, tool_choice: dict) -> dict:
        """Convert Anthropic-style tool_choice to OpenAI/Groq format."""
        if tool_choice and tool_choice.get("type") == "tool":
            return {
                "type": "function",
                "function": {"name": tool_choice["name"]}
            }
        return "auto"

    async def call_llm(
        self,
        incident_id: str,
        system_prompt: str,
        user_prompt: str,
        tools: list[dict] = None,
        tool_choice: dict = None,
        max_tokens: int = 4000,
    ) -> dict:
        """Call Groq LLM with structured tool output and full error handling."""
        if not self.client:
            self.logger.warn("no_api_key", agent=self.name.value)
            return self._fallback_response(incident_id)

        start = time.time()
        retries = 0
        omium_checkpoint(f"{self.name.value}.llm_call", {"incident_id": incident_id, "model": self.model})

        while retries <= MAX_RETRY_PER_AGENT:
            try:
                kwargs = {
                    "model": self.model,
                    "max_tokens": max_tokens,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }

                if tools:
                    kwargs["tools"] = self._convert_tools_to_openai(tools)
                if tool_choice:
                    kwargs["tool_choice"] = self._convert_tool_choice(tool_choice)

                response = await self.client.chat.completions.create(**kwargs)
                duration = (time.time() - start) * 1000

                message = response.choices[0].message
                result = {}

                # Extract tool calls (OpenAI format)
                if message.tool_calls:
                    for tc in message.tool_calls:
                        try:
                            result = json.loads(tc.function.arguments)
                        except json.JSONDecodeError:
                            result = {"_raw": tc.function.arguments}

                        await self.emit(
                            incident_id, EventType.TOOL_CALL,
                            f"LLM tool call: {tc.function.name}",
                            tool_name=tc.function.name,
                            duration_ms=duration,
                        )

                # Extract text content if no tool calls
                if not message.tool_calls and message.content:
                    result["_text"] = message.content

                self.logger.info(
                    "llm_call_complete",
                    agent=self.name.value,
                    duration_ms=round(duration),
                    has_tool_calls=bool(message.tool_calls),
                )

                return result

            except Exception as e:
                error_str = str(e)
                if "rate_limit" in error_str.lower() or "429" in error_str:
                    retries += 1
                    self.logger.warn("rate_limited", retry=retries)
                    import asyncio
                    await asyncio.sleep(2 ** retries)
                else:
                    self.logger.error("llm_error", error=error_str, traceback=traceback.format_exc())
                    await self.emit(
                        incident_id, EventType.AGENT_ERROR,
                        f"LLM call failed: {error_str[:100]}",
                    )
                    return self._fallback_response(incident_id)

        return self._fallback_response(incident_id)

    def _fallback_response(self, incident_id: str) -> dict:
        """Generate a graceful degradation response."""
        return {
            "error": "LLM call failed after retries",
            "confidence": 0.1,
            "findings": ["Tool call failed. Proceeding with available data."],
        }

    async def run(self, incident_id: str, input_data: dict) -> dict:
        """Override in subclasses."""
        raise NotImplementedError

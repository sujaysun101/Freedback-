"""AI-powered feedback translator (OpenAI v1 async client)."""

import json
import logging
from typing import Dict, List

from openai import AsyncOpenAI, RateLimitError

from app.core.config import settings

logger = logging.getLogger(__name__)


class TranslatorService:
    """Service for translating vague feedback into actionable design tasks."""

    SYSTEM_PROMPT = """You are an expert Art Director and Senior Designer with 15+ years of
experience. Your job is to translate vague, unclear client feedback into specific, actionable
design tasks for junior designers.

When you receive feedback, you should:
1. Identify the core intent behind the vague language
2. Break it down into 2-5 specific, actionable tasks
3. Use precise design terminology
4. Include specific measurements or percentages when relevant
5. Reference concrete design elements (colors, typography, spacing, etc.)

You MUST respond ONLY in valid JSON format with this exact structure:
{
  "tasks": [
    {
      "task": "Specific actionable task description",
      "estimated_time_minutes": 15,
      "difficulty_level": "easy"
    }
  ]
}

Difficulty levels: "easy", "medium", "hard"
Time estimates: realistic minutes (5-120)"""

    async def translate_feedback(self, feedback_text: str) -> List[Dict]:
        """Translate vague feedback into actionable tasks using OpenAI v1."""
        try:
            response = await self._call_openai(feedback_text)
            tasks_data = json.loads(response)
            if "tasks" not in tasks_data:
                raise ValueError("Invalid response format from AI")
            return tasks_data["tasks"]
        except json.JSONDecodeError as e:
            logger.error("Failed to parse AI response as JSON: %s", type(e).__name__)
            return self._fallback_tasks(feedback_text)
        except Exception as e:
            logger.error("Error translating feedback: %s", type(e).__name__)
            return self._fallback_tasks(feedback_text)

    async def _call_openai(self, feedback_text: str) -> str:
        """Call OpenAI v1 async client with fallback model on rate limit."""
        client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY, timeout=20.0)
        messages = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {"role": "user", "content": feedback_text},
        ]
        try:
            response = await client.chat.completions.create(
                model=settings.OPENAI_MODEL,
                messages=messages,
                temperature=0.7,
                max_tokens=1000,
                response_format={"type": "json_object"},
            )
            return response.choices[0].message.content or ""
        except RateLimitError:
            logger.warning("Rate limited on primary model, trying fallback")
            response = await client.chat.completions.create(
                model=settings.OPENAI_FALLBACK_MODEL,
                messages=messages,
                temperature=0.7,
                max_tokens=1000,
                response_format={"type": "json_object"},
            )
            return response.choices[0].message.content or ""

    def _fallback_tasks(self, feedback_text: str) -> List[Dict]:
        """Generate fallback tasks if AI fails."""
        return [
            {
                "task": f"Review and interpret the following feedback: '{feedback_text[:100]}'",
                "estimated_time_minutes": 30,
                "difficulty_level": "medium",
            },
            {
                "task": (
                    "Create 3 design variations exploring different interpretations "
                    "of the feedback"
                ),
                "estimated_time_minutes": 60,
                "difficulty_level": "medium",
            },
            {
                "task": "Schedule a 15-minute call with the client to clarify their requirements",
                "estimated_time_minutes": 15,
                "difficulty_level": "easy",
            },
        ]

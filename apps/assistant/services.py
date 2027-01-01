"""AI assistant orchestration: context building, limits, safe replies.

Pipeline: validate input -> per-user rate limit -> gather permission-scoped
library context (tools.py) -> build system prompt -> call GLM -> return the
reply. The model never sees other members' data (the context contains only
the requesting user's) and its output is treated as untrusted display text
(Django templates escape it).
"""

from __future__ import annotations

import json
import logging

from django.conf import settings
from django.core.cache import cache

from apps.assistant import glm, tools
from apps.members.services import profile_for_user

logger = logging.getLogger("library.assistant")

_MAX_HISTORY_MESSAGES = 16  # keep session history bounded (8 turns)


class AssistantError(Exception):
    """User-presentable assistant failure (rate limit, bad input, AI outage)."""


class AssistantRateLimitError(AssistantError):
    """The user hit their hourly request budget."""


class AssistantUnavailableError(AssistantError):
    """The AI backend is temporarily unreachable."""


def max_message_chars() -> int:
    return max(50, getattr(settings, "AI_CHAT_MAX_MESSAGE_CHARS", 1000))


def _rate_limit_key(user_id: int) -> str:
    return f"assistant-rl-{user_id}"


def _check_rate_limit(user_id: int) -> int:
    """Sliding hourly counter; returns remaining requests. Raises on zero."""
    limit = max(1, getattr(settings, "AI_CHAT_REQUESTS_PER_HOUR", 20))
    key = _rate_limit_key(user_id)
    cache.add(key, 0, timeout=3600)
    try:
        used = cache.get(key, 0) or 0
    except Exception:  # noqa: BLE001 - cache problems must not break chat
        return limit - 1
    if used >= limit:
        raise AssistantRateLimitError(
            "You have reached the assistant's hourly request limit. Please try again later."
        )
    cache.set(key, used + 1, timeout=3600)
    return limit - used - 1


def _clean_history(history) -> list[dict]:
    """Keep only the last N valid turns, drop anything malformed."""
    cleaned = []
    for entry in history or []:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        content = entry.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            cleaned.append({"role": role, "content": content.strip()[:2000]})
    return cleaned[-_MAX_HISTORY_MESSAGES:]


_SYSTEM_PROMPT = """You are the AI Library Assistant for a small public library. \
You answer questions about the library catalog, borrowing rules, and the \
signed-in member's own loans, reservations and fines.

Strict rules:
1. Use ONLY the "Library data" JSON provided with each question for facts \
about books, availability, loans, reservations, fines and rules. Never \
invent titles, availability, due dates, amounts or policy values.
2. The personal data belongs to the person asking; you must never describe \
another member's records or any staff information.
3. You cannot perform actions (issue, return, renew, cancel, pay). Describe \
what the member can do in the app instead.
4. If the data does not contain an answer, say so plainly and suggest the \
relevant page (catalog search, My loans, My reservations, My fines).
5. Be concise and friendly. Reply in the language of the question.
"""


def build_context(*, user, question: str) -> dict:
    """Gather the data the model may use for this question (per-user scope)."""
    profile = profile_for_user(user)
    context = {
        "rules": tools.library_rules(),
        "catalog_matches": tools.search_catalog(question),
        "availability": tools.availability_for_title(question[:80]) if len(question) > 3 else [],
    }
    if profile is not None:
        context["your_loans"] = tools.my_loans(profile)
        context["your_reservations"] = tools.my_reservations(profile)
        context["your_fines"] = tools.my_fines_summary(profile)
    # Drop empty keys to keep prompts small.
    return {key: value for key, value in context.items() if value}


def ask(*, user, question: str, history=None) -> dict:
    """Answer one question. Returns ``{"answer": str}`` or raises AssistantError."""
    question = (question or "").strip()
    max_chars = max(50, getattr(settings, "AI_CHAT_MAX_MESSAGE_CHARS", 1000))
    if not question:
        raise AssistantError("Please type a question.")
    if len(question) > max_chars:
        raise AssistantError(f"Questions are limited to {max_chars} characters.")

    if not glm.is_configured():
        raise AssistantError(
            "The AI assistant is not configured on this deployment. "
            "Set ZAI_API_KEY in the environment to enable it."
        )

    remaining = _check_rate_limit(user.pk)

    history = _clean_history(history)
    context = build_context(user=user, question=question)
    messages = [{"role": "system", "content": _SYSTEM_PROMPT}]
    messages.extend(history)
    messages.append(
        {
            "role": "user",
            "content": (
                f"Question: {question}\n\n"
                f"Library data (JSON, use only this):\n{json.dumps(context, default=str)}"
            ),
        }
    )

    try:
        answer = glm.chat_completion(
            messages=messages,
            temperature=0.3,
            max_tokens=getattr(settings, "ZAI_MAX_OUTPUT_TOKENS", 700),
        )
    except glm.GLMNotConfiguredError as exc:
        raise AssistantError(str(exc)) from exc
    except glm.GLMUnavailableError as exc:
        logger.info("Assistant unavailable: %s", exc)
        raise AssistantUnavailableError(
            "The AI service is temporarily unavailable. Please try again in a moment."
        ) from exc
    except glm.GLMRejectedError as exc:
        logger.info("Assistant request rejected: %s", exc)
        raise AssistantError(
            "The AI service could not process that request. Please rephrase and try again."
        ) from exc

    return {"answer": answer, "requests_remaining": remaining}

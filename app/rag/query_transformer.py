"""Conversational Query Rewriting & Multi-Query Expansion using Groq Fast Model."""

import json

from app.core.config import get_settings
from app.core.logging import get_logger
from app.rag.groq_client import GroqLLMClient
from app.schemas.memory import ConversationTurnSchema

logger = get_logger(__name__)


async def rewrite_and_expand_query(
    groq_client: GroqLLMClient,
    user_message: str,
    recent_turns: list[ConversationTurnSchema],
    rolling_summary: str = "",
) -> tuple[str, list[str]]:
    """Rewrite ambiguous follow-ups into a standalone query and generate multi-query variants.

    Returns:
        (primary_rewritten_query, list_of_queries_for_hybrid_retrieval)
    """
    settings = get_settings()
    if not settings.rag_enable_query_rewrite:
        return user_message, [user_message]

    history_snippet = "\n".join(
        f"{t.role}: {t.content}" for t in recent_turns[-4:]
    )

    system_prompt = (
        "You are a search query optimizer for Nahdi Pharmacies (Saudi Arabia) RAG system. "
        "Given optional conversation context and the user's latest message, return strict JSON with:\n"
        '{"standalone_query": "...", "expanded_queries": ["...", "..."]}\n'
        "Rules:\n"
        "1. Resolve pronouns/references using conversation history.\n"
        "2. Keep product names, Nahdi services (Nuhdeek, Wasfaty, Nahdi Online), and medical terms accurate.\n"
        "3. Provide 1-2 complementary search variants (e.g. MSA Arabic + English keyword equivalent) "
        "to maximize retrieval recall across bilingual Nahdi documents."
    )

    user_prompt = (
        f"Summary: {rolling_summary or 'None'}\n"
        f"Recent History:\n{history_snippet or 'None'}\n\n"
        f"Latest User Message: {user_message}"
    )

    try:
        raw_json = await groq_client.generate_chat_completion(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            model=settings.groq_fast_model,
            temperature=0.0,
            max_tokens=220,
            json_mode=True,
        )
        parsed = json.loads(raw_json)
        standalone = str(parsed.get("standalone_query") or user_message).strip()
        variants = [standalone]
        if settings.rag_enable_multi_query:
            for item in parsed.get("expanded_queries", [])[:2]:
                cleaned = str(item).strip()
                if cleaned and cleaned not in variants:
                    variants.append(cleaned)
        return standalone, variants
    except Exception as exc:
        logger.warning("query_rewrite_fallback_to_original", error=str(exc))
        return user_message, [user_message]

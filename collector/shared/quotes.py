"""Pulls a verbatim quote by a named person out of article text with the AI."""
import re
from typing import Optional

from collector.shared import llm_client


def _normalize_for_match(text: str) -> str:
    text = (text or "").lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


def _extract_real_quote(exec_name: str, article_text: str) -> Optional[str]:
    """Asks the model (the "quotes" AI feature, src/llm_policy.py) for a direct quote from
    exec_name in the article. Returns None when AI is off, nothing is found, or the returned
    text doesn't appear word for word in the article: a paraphrase or an invented line is never
    shown as a verified quote."""
    prompt = (
        f"The following is raw text scraped from a news article or blog post. "
        f"Find a direct, attributable quote or statement from \"{exec_name}\" if one is literally "
        f"present in the text below. Copy it exactly, word for word. If no such quote or statement "
        f"from this specific person exists in the text, respond with exactly: NONE\n\nText:\n{article_text}"
    )
    text = llm_client.chat(
        "quotes",
        [{"role": "system", "content": "You extract only real, verbatim, attributable quotes. Never invent or paraphrase. If uncertain, respond NONE."},
         {"role": "user", "content": prompt}],
        max_tokens=180, temperature=0.0,
    )
    if not text or text.upper().startswith("NONE"):
        return None
    quote = text.strip().strip('"“”').strip()
    if len(quote) < 20 or _normalize_for_match(quote) not in _normalize_for_match(article_text):
        return None
    return quote

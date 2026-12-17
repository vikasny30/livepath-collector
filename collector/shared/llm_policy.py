"""Which LivePath features may use an AI model, and from where.

LivePath never makes a paid AI call. The only model provider is Groq's free tier, used only
when the Space secret GROQ_API_KEY is set (a free GroqCloud key, no card on file), and only
for the features listed in LIVEPATH_AI_FEATURES (comma-separated; default "resume"):

    resume    read an uploaded resume into a profile
    chat      answer the sidebar chat from LivePath's data
    quotes    pull a verbatim executive quote out of a news article
    job_prep  write the hedged "likely context" note for a job
    insight   the two-sentence summary on the AI Recommendations tab

Every feature also has a no-AI path, used whenever AI is off, the daily cap
(LIVEPATH_AI_DAILY_CAP, default 500 calls) is reached, or a call fails."""

import os

FEATURES = ("resume", "chat", "quotes", "job_prep", "insight")
FEATURES_ENV = "LIVEPATH_AI_FEATURES"
DEFAULT_FEATURES = "resume"
KEY_ENV = "GROQ_API_KEY"


def enabled_features() -> set:
    raw = os.environ.get(FEATURES_ENV)
    raw = DEFAULT_FEATURES if raw is None else raw
    return {f.strip().lower() for f in raw.split(",") if f.strip().lower() in FEATURES}


def llm_enabled(feature: str) -> bool:
    """True when a free provider is configured and this feature is switched on."""
    return bool(os.environ.get(KEY_ENV, "").strip()) and feature in enabled_features()

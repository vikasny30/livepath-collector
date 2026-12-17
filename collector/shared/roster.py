"""Leaders tracked by hand, by company (name and role only). The collector adds the leaders it
finds itself to Supabase; this list is where it starts."""
import json
import os

with open(os.path.join(os.path.dirname(__file__), "roster.json"), encoding="utf-8") as f:
    TARGET_ROSTER = json.load(f)

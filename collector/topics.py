"""Topic tags for statements and roles, from the same topic list the matching uses
(src/candidate_matcher.DOMAIN_RULES), so "relevant to this role" means the same thing
everywhere."""
import re
from typing import List

from collector.shared.domain_rules import DOMAIN_RULES


def tag(text: str) -> List[str]:
    t = (text or "").lower()
    return [label for pattern, label in DOMAIN_RULES if re.search(pattern, t)]


def overlap(a: List[str], b: List[str]) -> List[str]:
    sb = set(b or [])
    return [x for x in (a or []) if x in sb]

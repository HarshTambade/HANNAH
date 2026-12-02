"""'Continue my X': bring back what is stored about X, and nothing else.

    continue my rover project          resume my grant report
    continue working on the website    where was I on the thesis
    pick up where I left off on the thesis

continue_context(memory, text, workspace) answers None when the text isn't
such a request, meaning a caller should plan it as usual. Otherwise it answers with
the stored project, task, workflow and conversation-summary memories whose
words match X (in the current workspace, and in a workspace named after X),
newest first, each with when it was stored and last corrected, and a plain
answer listing them. With nothing stored, the answer says so: it never
guesses, summarises from a model, or fills in what X might be. Kinds the
person turned off are not used.

When X looks like media or a transfer ("continue my music", "resume my
download", "resume my playlist on spotify") and nothing is stored about it,
the answer is None too: that is an ordinary request for the planner, not a
question about memory. With something stored about it, the stored context is
returned.

NOT WIRED IN YET: this is a library function. Nothing in pipeline.py or
server.py calls it, so "continue my X" typed into the app or `hannah-os ask`
is planned like any other request today. Calling it before planning in
Intelligence.ask is pending with the pipeline/server owner.
"""
from __future__ import annotations

import re
import time
from typing import List, Optional

from ..memory import Memory, keywords

CONTINUITY_KINDS = ("project", "task", "workflow", "conversation")
LIMIT = 10
# Words that say what sort of thing X is rather than which one; they don't pick memories on their own.
GENERIC = frozenset("project projects task tasks work workflow workflows conversation conversations chat thing things stuff "
                    "job jobs session where left off".split())
# Topics that are things to play or move, not work to remember: with nothing stored, these go to the planner.
MEDIA_OR_TRANSFER = frozenset(_w[:-1] if len(_w) > 3 and _w.endswith("s") and not _w.endswith("ss") else _w for _w in (
    "music song songs playlist playlists playback play album track tracks podcast podcasts audiobook audiobooks radio "
    "video videos movie movies film show shows episode episodes series stream streaming spotify youtube netflix "
    "download downloads upload uploads transfer transfers copy copying backup backups sync syncing install installation "
    "update updates upgrade torrent print printing game".split()))
_ARTICLE = r"(?:(?:my|the|our|that|this)\s+)?"
_OPENER = r"^(?:please\s+|ok(?:ay)?\s+|hey\s+hannah,?\s+|hannah,?\s+)?(?:let'?s\s+)?"
# "continue/resume" only with "my"/"our" or "working on": "continue the download" or "resume playback" is an
# ordinary request for the planner, not a question about memory.
PATTERNS = [
    re.compile(_OPENER + r"(?:continue|resume)\s+(?:with\s+|on\s+)?(?:my|our)\s+(?P<topic>.+)$", re.I),
    re.compile(_OPENER + r"(?:continue|resume)\s+(?:work(?:ing)?\s+on|with\s+work\s+on)\s+" + _ARTICLE + r"(?P<topic>.+)$", re.I),
    re.compile(r"^(?:hannah,?\s+)?where\s+(?:was|were|am|are)\s+(?:i|we)\s+(?:on|with|in|at)\s+" + _ARTICLE + r"(?P<topic>.+)$", re.I),
    re.compile(r"^(?:let'?s\s+)?pick\s+up\s+where\s+(?:i|we)\s+left\s+off\s+(?:on|with|in)\s+" + _ARTICLE + r"(?P<topic>.+)$", re.I),
]


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _words(text: str) -> set:
    return {_stem(word) for word in keywords(text)}


def parse(text: str) -> Optional[str]:
    """X from 'continue my X' and its variants, or None."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip()).rstrip(" .!?")
    for pattern in PATTERNS:
        found = pattern.match(cleaned)
        if found:
            topic = found.group("topic").strip(" .!?\"'")
            return topic or None
    return None


def _when(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch))


def continue_context(memory: Optional[Memory], text: str, workspace: str = "default", limit: int = LIMIT) -> Optional[dict]:
    """None when `text` isn't a 'continue my X' request; otherwise only what is stored about X."""
    topic = parse(text)
    if topic is None:
        return None
    words = _words(topic)
    specific = words - GENERIC
    wanted = specific or words
    out = {"topic": topic, "workspace": workspace, "found": False, "memories": []}
    if memory is None:
        if words & MEDIA_OR_TRANSFER:
            return None
        out["answer"] = f"OS memory isn't available, so there's nothing stored to continue {topic} from."
        return out
    if not wanted:
        out["answer"] = f"I don't have anything stored about “{topic}”."
        return out
    disabled = memory.disabled_kinds()
    kinds = [kind for kind in CONTINUITY_KINDS if kind not in disabled]
    scopes = [workspace]
    for scope in memory.workspaces():
        name = scope["workspace"]
        if name != workspace and _words(name.replace("-", " ").replace("_", " ").replace(".", " ")) & specific:
            scopes.append(name)
    scored = []
    for scope in scopes:
        named_scope = scope != workspace
        for kind in kinds:
            for item in memory.list(scope, kind, limit=2000):
                overlap = len(wanted & _words(item["text"]))
                if overlap or named_scope:
                    scored.append((overlap, item["updated"], item))
    scored.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    seen, chosen = set(), []
    for _, _, item in scored:
        if item["uid"] not in seen:
            seen.add(item["uid"])
            chosen.append(item)
        if len(chosen) >= limit:
            break
    chosen.sort(key=lambda item: item["updated"], reverse=True)
    out["memories"] = [{"id": item["id"], "kind": item["kind"], "workspace": item["workspace"], "text": item["text"],
                        "created": item["created"], "updated": item["updated"]} for item in chosen]
    if not chosen and words & MEDIA_OR_TRANSFER:
        return None
    if not chosen:
        skipped = f" ({', '.join(sorted(set(CONTINUITY_KINDS) & disabled))} memories are turned off)" if set(CONTINUITY_KINDS) & disabled else ""
        out["answer"] = (f"I don't have anything stored about “{topic}”{skipped}, so I can't pick it up from memory. "
                         "Tell me where you are with it, and I can remember it for next time.")
        return out
    out["found"] = True
    lines = [f"Here's what I have stored about “{topic}”, newest first:"]
    for item in chosen:
        corrected = f", corrected {_when(item['updated'])}" if item["updated"] != item["created"] else ""
        scope = f", {item['workspace']}" if item["workspace"] != workspace else ""
        lines.append(f"- {item['text']} ({item['kind']}{scope}; stored {_when(item['created'])}{corrected})")
    out["answer"] = "\n".join(lines)
    return out

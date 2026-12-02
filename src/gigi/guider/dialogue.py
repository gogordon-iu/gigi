"""
Conversation between Gigi and the traveller.

Spoken (Vosk) or typed / browser-dictated (web dashboard) utterances go
through :meth:`ConversationManager.handle`. Safety commands are matched with
simple rules first so they are instant and work offline ("stop", "go",
"help"). Everything else that is a question about the surroundings can be
answered by an LLM (Ollama / OpenAI / Azure, via Gigi's existing client) that
gets the current scene description as context; without an LLM, Gigi answers
from the scene description directly.

Replies are one or two short sentences - the user's ears stay free.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

logger = logging.getLogger(__name__)

HELP_TEXT = ("You can say: take me to a place, explore, stop, go, what's ahead, read the sign, "
             "where am I, quiet mode, detailed mode, teach me the taps, or help me in an emergency.")


@dataclass
class Intent:
    name: str
    arg: str = ""


# Ordered: first match wins. Safety intents come first.
_RULES: list[tuple[str, str]] = [
    ("emergency", r"\b(help me|emergency|i('m| am) (hurt|lost|falling)|call (for )?help|i fell|sos)\b"),
    ("stop", r"^(stop|halt|wait|hold( on| up)?|freeze|pause)\b|\bstop (now|here|please)\b"),
    ("cancel", r"\b(cancel|never ?mind|end (the )?(route|guidance)|forget it)\b"),
    ("go", r"^(go|continue|resume|keep going|go ahead|let'?s go|ok(ay)? go|proceed|i'?m ready|yes go)\b"),
    ("goto", r"\b(take me to|guide me to|lead me to|bring me to|navigate to|go to|find|walk me to|"
             r"i want to go to|i need to get to|where is)\s+(?P<arg>.+)"),
    ("explore", r"\b(explore|just walk|lead (me )?(forward|ahead|on)|walk (straight|forward))\b"),
    ("describe", r"\b(what'?s|what is) (ahead|in front|around|there)|what do you see|describe|"
                 r"anything (ahead|in front)|is (it|the path) clear"),
    ("read", r"\b(read|what does (it|the sign) say|sign say|room number)\b"),
    ("status", r"\b(where am i|status|where are we|how far|are we there)\b"),
    ("quiet", r"\b(quiet|less (talk|detail)|silent|stop talking|shh+)\b"),
    ("detailed", r"\b(detailed|more detail|tell me more|talk more|verbose)\b"),
    ("wheel", r"\bwheel mode\b"),
    ("bag", r"\bbag mode\b"),
    ("training", r"\b(teach|train|practice|learn|show) (me )?(the )?(taps|tap patterns|patterns|vibrations)\b"),
    ("repeat", r"\b(repeat|say (that|it) again|pardon|what did you say)\b"),
    ("help", r"^(help|what can you do|commands|options)\b"),
    ("thanks", r"\b(thank(s| you)|cheers)\b"),
    ("greet", r"^(hi|hello|hey)( gigi)?\b"),
]
_COMPILED = [(n, re.compile(p, re.I)) for n, p in _RULES]


def parse_intent(text: str) -> Optional[Intent]:
    t = text.strip().lower()
    t = re.sub(r"^(hey |ok |okay )?gigi[, ]*", "", t)
    for name, rx in _COMPILED:
        m = rx.search(t)
        if m:
            arg = m.groupdict().get("arg") or ""
            return Intent(name, arg.strip(" .?!"))
    return None


@dataclass
class Turn:
    role: str  # user | gigi
    text: str
    t: float = field(default_factory=time.time)
    source: str = ""

    def to_dict(self) -> dict:
        return {"role": self.role, "text": self.text, "t": self.t, "source": self.source}


class ConversationManager:
    """
    ``actions`` is a dict of callbacks provided by the runtime:
    goto(phrase)->str, explore(), stop(), go()->str, cancel(), emergency(text),
    describe()->str, read()->str, status()->str, set_detail(level),
    set_mode(mode)->str, training().
    """

    SYSTEM_PROMPT = (
        "You are Gigi, a guide robot helping a blind or visually impaired traveller. "
        "Answer in at most two short sentences. Use clock directions or left/right/ahead and "
        "distances in metres. Never tell the user it is safe to cross a street or take stairs - "
        "say what you see and that the decision is theirs. If unsure, say you are unsure."
    )

    def __init__(self, actions: dict[str, Callable], say: Callable[[str, bool], None],
                 llm=None, scene: Optional[Callable[[], str]] = None):
        self.actions = actions
        self.say = say
        self.llm = llm
        self.scene = scene or (lambda: "")
        self.history: list[Turn] = []
        self._last_reply = ""

    def log_robot(self, text: str, source: str = "auto") -> None:
        """Record something Gigi said on its own (hazard warnings etc.)."""
        self.history.append(Turn("gigi", text, source=source))
        del self.history[:-200]

    def _reply(self, text: str, urgent: bool = False) -> str:
        self._last_reply = text
        self.say(text, urgent)
        return text

    def handle(self, text: str, source: str = "voice") -> str:
        text = (text or "").strip()
        if not text:
            return ""
        self.history.append(Turn("user", text, source=source))
        intent = parse_intent(text)
        a = self.actions
        if intent is None:
            return self._reply(self._open_question(text))
        n = intent.name
        try:
            if n == "emergency":
                a["emergency"]("Emergency. Stopping. I'm alerting your contact on the dashboard.")
                return self._last_reply or "Emergency."
            if n == "stop":
                a["stop"]()
                return "Stopped."
            if n == "cancel":
                a["cancel"]()
                return "Cancelled."
            if n == "go":
                return a["go"]() or "Okay."
            if n == "goto":
                return self._reply(a["goto"](intent.arg))
            if n == "explore":
                a["explore"]()
                return "Exploring."
            if n == "describe":
                return self._reply(self._describe(text))
            if n == "read":
                return self._reply(a["read"]())
            if n == "status":
                return self._reply(a["status"]())
            if n in ("quiet", "detailed"):
                a["set_detail"](n)
                return self._reply("Quiet mode. I'll only speak for safety." if n == "quiet"
                                   else "Detailed mode. I'll describe more.")
            if n in ("wheel", "bag"):
                return self._reply(a["set_mode"](n))
            if n == "training":
                a["training"]()
                return "Starting tap training."
            if n == "repeat":
                return self._reply(self._last_reply or "I haven't said anything yet.")
            if n == "help":
                return self._reply(HELP_TEXT)
            if n == "thanks":
                return self._reply("You're welcome.")
            if n == "greet":
                return self._reply("Hi, I'm Gigi, your guide. Where would you like to go?")
        except Exception as exc:  # never crash the conversation
            logger.exception("Dialogue action %s failed", n)
            return self._reply(f"Sorry, something went wrong: {exc}")
        return self._reply("Sorry, I didn't catch that.")

    # ------------------------------------------------------------------
    def _describe(self, question: str) -> str:
        scene = self.scene()
        if self.llm is None:
            return scene
        return self._ask_llm(question, scene) or scene

    def _open_question(self, text: str) -> str:
        if self.llm is None:
            return "Sorry, I didn't catch that. Say help to hear what I can do."
        return self._ask_llm(text, self.scene()) or "Sorry, I don't know."

    def _ask_llm(self, question: str, scene: str) -> Optional[str]:
        try:
            prompt = f"Camera scene right now: {scene}\nTraveller says: {question}"
            ans = self.llm.get_completion(self.SYSTEM_PROMPT, prompt)
            if ans:
                ans = " ".join(ans.split())
                parts = re.split(r"(?<=[.!?])\s+", ans)
                return " ".join(parts[:2])
        except Exception as exc:
            logger.warning("LLM failed: %s", exc)
        return None


def create_llm(kind: str):
    """Reuse Gigi's existing LLM clients. Returns None if unavailable."""
    if kind in ("", "none", None):
        return None
    try:
        from gigi.interaction.llm import client as c

        if kind == "ollama":
            return c.OllamaLLMClient()
        if kind == "openai":
            return c.OpenAILLMClient()
        if kind == "azure":
            from gigi.interaction.llm.azure_client import AzureOpenAILLMClient

            return AzureOpenAILLMClient()
    except Exception as exc:
        logger.warning("LLM %s unavailable: %s", kind, exc)
    return None

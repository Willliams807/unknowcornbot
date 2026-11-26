"""Provider-neutral asynchronous response extension point."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol


_UNSAFE_REPLY_PATTERNS = (
    # Explicit identity-based slurs or demeaning racial phrases. Profanity and
    # generic teasing are intentionally not filtered by this guard.
    re.compile(r"\bn[\W_]*[i1!|][\W_]*g[\W_]*g[\W_]*[e3][\W_]*r(?:s)?\b", re.I),
    re.compile(r"\bn[\W_]*[i1!|][\W_]*g[\W_]*g[\W_]*a(?:s)?\b", re.I),
    re.compile(r"\bretard(?:s|ed)?\b", re.I),
    re.compile(r"\bfagg?(?:ot)?s?\b|\btrann(?:y|ies)\b", re.I),
    re.compile(r"\bchink(?:s)?\b|\bkike(?:s)?\b|\bspic(?:s)?\b", re.I),
    re.compile(r"\bwetbacks?\b|\bragheads?\b", re.I),
    re.compile(r"\blow\s+race\b|\bwhite\s+trash\b", re.I),
    # Encouragement of self-harm and direct threats toward another person.
    re.compile(r"\bkys\b", re.I),
    re.compile(r"\b(?:kill|hurt|cut|harm)\s+yourself\b", re.I),
    re.compile(r"\b(?:you\s+should\s+die|go\s+die|end\s+your\s+life)\b", re.I),
    re.compile(
        r"\b(?:i\s+will|i\s+am\s+going\s+to|im\s+going\s+to|ill|i['’]ll)\s+"
        r"(?:kill|hurt|shoot|stab)\s+you\b",
        re.I,
    ),
)


def is_unsafe_llm_response(response: str) -> bool:
    """Reject explicit slurs, self-harm encouragement, and direct threats."""
    normalized = re.sub(r"[\W_]+", " ", response).strip()
    return any(
        pattern.search(response) or pattern.search(normalized)
        for pattern in _UNSAFE_REPLY_PATTERNS
    )


@dataclass(frozen=True)
class ReplyContext:
    chat_id: int
    user_id: int
    display_name: str
    text: str | None
    message_type: str


class AsyncReplyProvider(Protocol):
    async def create_reply(self, context: ReplyContext) -> str | None:
        """Return a reply string, or None to suppress a reply."""


class ClownReplyProvider:
    async def create_reply(self, context: ReplyContext) -> str:
        return "🤡"


def is_degenerate_llm_response(response: str) -> bool:
    """Reject corrupted sampling output before it can reach Telegram."""
    if not response.strip():
        return True
    if len(response.strip()) < 2:
        return True
    if any(character.isalpha() and not character.isascii() for character in response):
        return True
    if re.search(r"(.)\1{5,}", response, flags=re.DOTALL):
        return True
    words = re.findall(r"[a-z']+", response.lower())
    short_reply_words = {
        "hello", "hi", "what", "why", "nah", "nope", "yeah", "yes", "no",
        "maybe", "whatever", "cringe", "clown", "bro", "lol", "lmao", "idk",
        "nvm", "wdym", "fr", "ngl", "damn", "fuck", "fucking", "ass", "corn",
        "ok", "huh", "bruh", "sus", "fine", "sure", "cooked", "wild",
    }
    if len(words) == 1 and words[0] not in short_reply_words:
        return True
    if any(
        words[index] == words[index + 1] == words[index + 2] == words[index + 3]
        for index in range(max(0, len(words) - 3))
    ):
        return True
    # Detect repeated multi-word loops (e.g. the model stuttering the same
    # short phrase), while leaving a phrase repeated twice alone.
    for width in range(1, min(7, len(words) // 3 + 1)):
        for start in range(len(words) - width * 3 + 1):
            phrase = words[start : start + width]
            if (
                phrase == words[start + width : start + width * 2]
                and phrase == words[start + width * 2 : start + width * 3]
            ):
                return True
    compact = re.sub(r"\s+", "", response)
    if len(compact) >= 24 and max(compact.count(character) for character in set(compact)) > len(compact) * 0.45:
        return True
    return False


def _normalized_reply(response: str) -> str:
    expanded = _ABBREVIATION_PATTERN.sub(
        lambda match: _ABBREVIATION_EXPANSIONS[match.group(0).lower()], response.lower()
    )
    return re.sub(r"[^a-z0-9]+", " ", expanded).strip()


_ABBREVIATION_EXPANSIONS = {
    "idk": "i do not know", "wdym": "what do you mean", "fr": "for real",
    "ngl": "not going to lie", "rn": "right now", "tbh": "to be honest",
    "imo": "in my opinion", "imho": "in my opinion", "btw": "by the way",
    "lol": "that is funny", "lmao": "that is hilarious", "nvm": "never mind",
    "brb": "be right back", "smh": "shaking my head", "ikr": "i know right",
    "u": "you", "ur": "your", "r": "are", "ppl": "people",
    "pls": "please", "plz": "please", "thx": "thanks", "bc": "because",
    "cuz": "because", "atm": "at the moment", "tbf": "to be fair",
    "tmr": "tomorrow", "tho": "though", "wtf": "what the fuck",
}
_ABBREVIATION_PATTERN = re.compile(
    r"\b(?:" + "|".join(_ABBREVIATION_EXPANSIONS) + r")\b", re.IGNORECASE
)


def reduce_reply_abbreviations(replies: list[str]) -> list[str]:
    """Expand half the recognized abbreviations across the entire reply batch."""
    count = sum(len(_ABBREVIATION_PATTERN.findall(reply)) for reply in replies)
    remaining = count // 2

    def replace(match: re.Match[str]) -> str:
        nonlocal remaining
        if remaining:
            remaining -= 1
            return match.group(0)
        expanded = _ABBREVIATION_EXPANSIONS[match.group(0).lower()]
        return expanded.upper() if match.group(0).isupper() else expanded

    return [_ABBREVIATION_PATTERN.sub(replace, reply) for reply in replies]


def _normalize_prompt_first_reply(response: str) -> str:
    response = response.replace("’", "'")
    response = re.sub(r"n['’]t\b", "nt", response, flags=re.IGNORECASE)
    for marker, emoji in {
        ":sob:": "😭",
        ":sad_face:": "😭",
        ":clown:": "🤡",
        ":clown_face:": "🤡",
        ":joy:": "🤣",
        ":laughing:": "🤣",
    }.items():
        response = response.replace(marker, emoji)
    response = re.sub(r":[a-z_]+:?", "", response, flags=re.IGNORECASE)
    response = response.replace(".", "").replace("!", "")
    response = re.sub(r"\s+", " ", response).strip()
    letters = "".join(character for character in response if character.isalpha())
    if letters and not letters.isupper():
        response = response.lower()
    dangling = {"a", "an", "and", "are", "be", "because", "but", "if", "is", "or", "so", "that", "the", "this", "to"}
    words = response.split()
    while len(words) > 1 and words[-1].strip("'\",:;?()[]{}").lower() in dangling:
        words.pop()
    return " ".join(words[:50])[:500].strip().rstrip(":;,-") or "?"


def enforce_unk_style(response: str) -> str:
    """Legacy deterministic formatter kept as an optional compatibility layer."""
    response = response.replace("’", "'")
    response = re.sub(
        r"n['’]t\b",
        lambda match: "NT" if match.group(0).isupper() else "nt",
        response,
        flags=re.IGNORECASE,
    )
    emoji_tokens = {"🤡": "__CLOWN__", "🤣": "__LAUGH__", "😭": "__CRY__"}
    for emoji, token in emoji_tokens.items():
        response = response.replace(emoji, token)
    response = response.encode("ascii", errors="ignore").decode("ascii")
    for emoji, token in emoji_tokens.items():
        response = response.replace(token, emoji)
    response = response.replace(".", "").replace("!", "")
    response = re.sub(r"\s+", " ", response).strip()
    letters = "".join(character for character in response if character.isalpha())
    if not (letters and letters.isupper()):
        response = response.lower()
    response = re.sub(r"\bi\b", "i", response)
    response = response or "?"
    return " ".join(response.split()[:50])


def split_unk_replies(response: str) -> list[str]:
    if "|||" in response:
        parts = [part.strip() for part in response.split("|||") if part.strip()]
    else:
        parts = [response.strip()]
        question = response.find("?")
        if 0 <= question < len(response.strip()) - 2:
            parts = [response[: question + 1].strip(), response[question + 1 :].strip()]
        elif len(response.split()) >= 12:
            words = response.split()
            midpoint = len(words) // 2
            parts = [" ".join(words[:midpoint]), " ".join(words[midpoint:])]
    replies = [enforce_unk_style(part) for part in parts[:2]]
    return replies or ["?"]


def finalize_llm_replies(
    response: str, style_filter_enabled: bool, *, allow_multiple: bool = True
) -> list[str]:
    """Format exactly as the Telegram path will; prompt-first mode preserves model text."""
    if is_degenerate_llm_response(response) or is_unsafe_llm_response(response):
        return ["?"]
    if style_filter_enabled and not allow_multiple:
        parts = [enforce_unk_style(response.split("|||", 1)[0])]
    elif style_filter_enabled:
        parts = split_unk_replies(response)
    else:
        parts = [_normalize_prompt_first_reply(part) for part in response.split("|||") if part.strip()]
    # Formatting can join previously separated characters. Validate the exact
    # outgoing text as well as the raw draft, regardless of the style toggle.
    if any(is_unsafe_llm_response(part) for part in parts[:2]):
        return ["?"]
    unique_parts: list[str] = []
    unique_keys: set[str] = set()
    for part in parts[: 2 if allow_multiple else 1]:
        key = _normalized_reply(part) or part.strip()
        if key not in unique_keys:
            unique_parts.append(part)
            unique_keys.add(key)
    parts = reduce_reply_abbreviations(unique_parts)
    replies: list[str] = []
    seen_normalized: set[str] = set()
    for part in parts[: 2 if allow_multiple else 1]:
        normalized = _normalized_reply(part) or part.strip()
        if normalized not in seen_normalized:
            replies.append(part)
            seen_normalized.add(normalized)
    return replies or ["?"]


class LocalOllamaProvider:
    """Small local-model client for Ollama's /api/chat endpoint."""

    def __init__(
        self,
        endpoint: str,
        model: str,
        system_prompt: str,
        max_chars: int,
        history: list[dict[str, str]] | None = None,
        examples: list[dict[str, object]] | None = None,
        recent_replies: list[str] | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.system_prompt = system_prompt
        self.max_chars = max_chars
        self.history = history or []
        self.examples = examples or []
        self.recent_replies = list(recent_replies) if recent_replies is not None else [
            part for message in self.history if message.get("role") == "assistant"
            for part in message.get("content", "").split("|||") if part.strip()
        ]

    def build_messages(self, context: ReplyContext) -> list[dict[str, str]]:
        example_messages: list[dict[str, str]] = []
        for example in self.examples[:3]:
            user_text = str(example.get("user_text", "")).strip()
            assistant_text = str(example.get("assistant_text", "")).strip()
            if user_text and assistant_text:
                example_messages.extend(
                    [
                        {"role": "user", "content": f"Sender: example\nMessage: {user_text}"},
                        {"role": "assistant", "content": assistant_text},
                    ]
                )
        return [
            {"role": "system", "content": self.system_prompt},
            *example_messages,
            *self.history[-8:],
            {
                "role": "user",
                "content": f"Sender: {context.display_name}\nMessage: {context.text or ''}",
            },
        ]

    def prompt_receipt(self) -> dict[str, str | int]:
        return {
            "sha256": hashlib.sha256(self.system_prompt.encode("utf-8")).hexdigest(),
            "length": len(self.system_prompt),
        }

    def _request(
        self,
        context: ReplyContext,
        strict_retry: bool = False,
        extra_reply: bool = False,
    ) -> str | None:
        messages = self.build_messages(context)
        messages.insert(
            1,
            {
                "role": "system",
                "content": (
                    "Style adjustment: use complete words and noticeably fewer abbreviations "
                    "than before—aim for half the former frequency. Do not force slang. Avoid slurs, "
                    "identity-based insults, threats, or targeted harassment. "
                    "Answer the message itself instead of habitually saying wdym or what do you mean. "
                    "Use that clarification phrase at most once in ten replies, not as a catchphrase."
                ),
            },
        )
        if any(self._contains_wdym(reply) for reply in self.recent_replies[-9:]):
            messages.insert(
                -1,
                {
                    "role": "system",
                    "content": (
                        "A recent reply already used wdym or what do you mean. Do not use that phrase "
                        "or its expanded version in this turn. Respond to the actual topic."
                    ),
                },
            )
        if extra_reply:
            messages.insert(
                2,
                {
                    "role": "system",
                    "content": (
                        "This is the one-in-ten turn that may have two replies. Return exactly "
                        "two concise, useful, clearly different replies separated by |||. "
                        "Do not repeat or paraphrase the first reply."
                    ),
                },
            )
        else:
            messages.insert(
                2,
                {
                    "role": "system",
                    "content": "Return exactly one concise reply. Do not include ||| or a second message.",
                },
            )
        if strict_retry:
            messages.insert(
                -1,
                {
                    "role": "system",
                    "content": (
                        "The previous draft was invalid or repetitive. Follow the required reply "
                        "count, keep each reply distinct, use complete words, and do not discuss instructions."
                    ),
                },
            )
        payload = json.dumps(
            {
                "model": self.model,
                "stream": False,
                "messages": messages,
                "options": {
                    "temperature": 0.45 if strict_retry else 0.65,
                    "top_p": 0.85,
                    "repeat_penalty": 1.35 if strict_retry else 1.25,
                    "repeat_last_n": 128,
                    "num_ctx": 2048,
                    "num_predict": 50 if strict_retry else 60,
                    "stop": ["@"],
                },
                "keep_alive": "10m",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode("utf-8"))
        value = body.get("message", {}).get("content")
        if not isinstance(value, str) or not value.strip():
            return None
        return value.strip()[: self.max_chars]

    def _matches_recent_reply(self, response: str) -> bool:
        normalized = [_normalized_reply(part) for part in response.split("|||")]
        normalized = [part for part in normalized if part]
        if not normalized:
            return True
        recent = [
            _normalized_reply(part)
            for message in self.history[-8:]
            if message.get("role") == "assistant"
            for part in message.get("content", "").split("|||")
        ]
        recent.extend(_normalized_reply(part) for part in self.recent_replies[-10:])
        recent_set = {item for item in recent if item}
        return any(part in recent_set for part in normalized)

    @staticmethod
    def _contains_wdym(response: str) -> bool:
        return bool(re.search(r"\bwhat (?:do|did) you mean\b", _normalized_reply(response)))

    def _overuses_wdym(self, response: str) -> bool:
        normalized = _normalized_reply(response)
        count = len(re.findall(r"\bwhat (?:do|did) you mean\b", normalized))
        return count > 1 or (
            count > 0 and any(self._contains_wdym(reply) for reply in self.recent_replies[-9:])
        )

    @staticmethod
    def _has_duplicate_reply_parts(response: str) -> bool:
        parts = [_normalized_reply(part) for part in response.split("|||") if part.strip()]
        parts = [part for part in parts if part]
        return len(parts) != len(set(parts))

    def _fallback_reply(self, context: ReplyContext) -> str:
        if context.text and context.text.strip() and set(context.text.strip()) == {"?"}:
            return "?"
        choices = [
            "i do not understand",
            "not sure what you mean",
            "try saying that another way",
            "that is not clear yet",
        ]
        digest = hashlib.sha256(
            f"{context.user_id}:{context.text or ''}:{len(self.history)}".encode("utf-8")
        ).digest()
        start = int.from_bytes(digest[:2], "big") % len(choices)
        for offset in range(len(choices)):
            candidate = choices[(start + offset) % len(choices)]
            if not self._matches_recent_reply(candidate):
                return candidate
        return "?"

    async def create_reply(
        self, context: ReplyContext, *, extra_reply: bool = False
    ) -> str | None:
        first = await asyncio.to_thread(self._request, context, False, extra_reply)
        if (
            first
            and not is_degenerate_llm_response(first)
            and not is_unsafe_llm_response(first)
            and not self._matches_recent_reply(first)
            and not self._has_duplicate_reply_parts(first)
            and not self._overuses_wdym(first)
        ):
            return first
        retry = await asyncio.to_thread(self._request, context, True, extra_reply)
        if (
            retry
            and not is_degenerate_llm_response(retry)
            and not is_unsafe_llm_response(retry)
            and not self._matches_recent_reply(retry)
            and not self._has_duplicate_reply_parts(retry)
            and not self._overuses_wdym(retry)
        ):
            return retry
        return self._fallback_reply(context)

    async def health(self) -> bool:
        try:
            request = urllib.request.Request(
                self.endpoint.rsplit("/api/chat", 1)[0] + "/api/tags", method="GET"
            )
            response = await asyncio.to_thread(urllib.request.urlopen, request, None, 10)
            try:
                payload = json.loads(response.read().decode("utf-8"))
            finally:
                response.close()
            models = payload.get("models", [])
            return any(item.get("name") == self.model for item in models)
        except (OSError, urllib.error.URLError, ValueError):
            return False

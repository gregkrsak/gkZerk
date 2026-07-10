# Filename: ZerkParser.py
# Project author: Greg M. Krsak
# License: MIT
# Contact: greg.krsak@gmail.com

"""Natural-language command parsing for gkZerk.

The parser is deliberately deterministic and dependency-free. It learns its
verbs and nouns from the loaded map, then adds a small amount of conventional
interactive-fiction grammar around that vocabulary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple


PARSER_BUILD = "2026-07-09-hotfix-3"


_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?")
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?|,")


@dataclass
class ParsedCommand:
    raw: str
    verb_id: Optional[str] = None
    verb: Optional[dict] = None
    direct_texts: List[str] = field(default_factory=list)
    direct_ids: List[str] = field(default_factory=list)
    indirect_text: Optional[str] = None
    indirect_id: Optional[str] = None
    preposition: Optional[str] = None
    corrected_words: List[Tuple[str, str]] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        return self.error is None and self.verb_id is not None


@dataclass
class ParseOutcome:
    commands: List[ParsedCommand] = field(default_factory=list)
    handled: bool = False


@dataclass
class _PendingClarification:
    original_text: str
    ambiguous_phrase: str
    candidate_ids: List[str]


@dataclass
class _Memory:
    last_command: Optional[str] = None
    last_verb_id: Optional[str] = None
    last_targets: List[str] = field(default_factory=list)
    pending: Optional[_PendingClarification] = None


@dataclass
class _AmbiguousNoun:
    phrase: str
    nouns: List[dict]


@dataclass
class _Candidate:
    noun: dict
    score: float
    scope_rank: int
    matched_phrase: str


class ZerkParser:
    """Parse map-defined verbs and nouns into executable game commands."""

    ARTICLES = {"a", "an", "the", "some", "my"}
    POLITE_PREFIXES = (
        "please ",
        "could you please ",
        "could you ",
        "would you please ",
        "would you ",
        "can you please ",
        "can you ",
        "will you please ",
        "will you ",
        "i want to ",
        "i would like to ",
        "i'd like to ",
        "let me ",
        "let's ",
        "try to ",
    )
    CLAUSE_SEPARATORS = {"then"}
    INDIRECT_PREPOSITIONS = {
        "with",
        "using",
        "to",
        "from",
        "on",
        "onto",
        "in",
        "into",
        "inside",
        "under",
        "over",
        "through",
        "against",
        "about",
    }
    LEADING_OBJECT_PREPOSITIONS = {
        "look": {"at", "toward", "towards"},
        "examine": {"at"},
        "listen": {"to"},
        "talk": {"to"},
        "speak": {"to"},
        "go": {"to", "toward", "towards"},
    }
    DIRECTION_WORDS = {
        "n": "north",
        "north": "north",
        "s": "south",
        "south": "south",
        "e": "east",
        "east": "east",
        "w": "west",
        "west": "west",
        "u": "up",
        "up": "up",
        "d": "down",
        "down": "down",
        "ne": "northeast",
        "northeast": "northeast",
        "nw": "northwest",
        "northwest": "northwest",
        "se": "southeast",
        "southeast": "southeast",
        "sw": "southwest",
        "southwest": "southwest",
        "in": "in",
        "inside": "in",
        "out": "out",
        "outside": "out",
    }
    DIRECTION_PREFIXES = {
        "go",
        "walk",
        "run",
        "head",
        "move",
        "travel",
        "proceed",
        "climb",
    }
    REPEAT_WORDS = {"again", "g", "repeat"}
    PRONOUNS_SINGULAR = {"it", "that", "this", "him", "her", "them"}
    PRONOUNS_PLURAL = {"them", "those", "these"}
    META_VERBS = {"look", "inventory", "quit", "flee", "wait", "score", "save", "restore"}
    TRANSITIVE_DEFAULTS = {
        "take", "drop", "use", "kill", "attack", "hit", "open", "close",
        "unlock", "lock", "read", "eat", "drink", "wear", "remove", "give",
        "show", "push", "pull", "turn", "switch", "light", "extinguish",
        "throw", "put", "insert", "search", "examine", "inspect",
    }
    ALL_WORDS = {"all", "everything"}

    STANDARD_ALIASES = {
        "look": {"l", "x", "examine", "inspect", "check"},
        "inventory": {"i", "inv"},
        "quit": {"q"},
        "take": {"pick up", "pick", "collect"},
        "drop": {"put down", "set down"},
        "use": {"operate", "turn on", "turn off"},
        "kill": {"hit", "strike"},
    }

    def __init__(self, model):
        self.model = model
        self._memory: Dict[str, _Memory] = {}
        self._verb_by_phrase: Dict[str, dict] = {}
        self._verb_phrases_by_length: List[Tuple[Tuple[str, ...], dict]] = []
        self._noun_phrases: Dict[str, List[dict]] = {}
        self.refresh_lexicon()

    def refresh_lexicon(self) -> None:
        """Rebuild indexes after a map changes its vocabulary at runtime."""
        self._verb_by_phrase.clear()
        self._noun_phrases.clear()

        for verb in self._model_collection("verbs"):
            canonical = self._normalize_phrase(str(verb.get("id", "")))
            if not canonical:
                continue
            phrases = {canonical}
            phrases.update(
                self._normalize_phrase(str(value))
                for value in verb.get("synonyms", []) or []
            )
            phrases.update(
                self._normalize_phrase(str(value))
                for value in verb.get("aliases", []) or []
            )
            phrases.update(self.STANDARD_ALIASES.get(canonical, set()))
            for phrase in phrases:
                if phrase:
                    self._verb_by_phrase.setdefault(phrase, verb)

        self._verb_phrases_by_length = sorted(
            ((tuple(phrase.split()), verb) for phrase, verb in self._verb_by_phrase.items()),
            key=lambda item: (-len(item[0]), -len(" ".join(item[0]))),
        )

        for noun in self._model_collection("nouns"):
            phrases = set(self._phrases_for_noun(noun))
            for phrase in phrases:
                self._noun_phrases.setdefault(phrase, []).append(noun)

    def parse(self, text: str, source_noun_id: str) -> ParseOutcome:
        cleaned = self._clean_input(text)
        if not cleaned:
            return ParseOutcome(handled=True)

        memory = self._memory.setdefault(source_noun_id, _Memory())

        # A one- or two-word reply after "Which key?" is interpreted as the
        # answer to that question, unless the player clearly starts a new command.
        if memory.pending and not self._text_begins_command(cleaned):
            clarified = self._apply_clarification(cleaned, memory.pending)
            if isinstance(clarified, str):
                cleaned = clarified
                memory.pending = None
            else:
                choices = [
                    str(self._noun_by_id(noun_id).get("short_desc", noun_id))
                    for noun_id in memory.pending.candidate_ids
                    if self._noun_by_id(noun_id)
                ]
                return ParseOutcome(
                    commands=[ParsedCommand(
                        raw=cleaned,
                        error="Please choose {}.".format(self._join_choices(choices)),
                    )],
                    handled=True,
                )
        elif memory.pending:
            memory.pending = None

        if cleaned in self.REPEAT_WORDS:
            if not memory.last_command:
                return ParseOutcome(
                    commands=[ParsedCommand(raw=cleaned, error="There is no previous command to repeat.")],
                    handled=True,
                )
            cleaned = memory.last_command

        # Classic IF ellipsis: after TAKE LANTERN, typing KNIFE means TAKE KNIFE.
        if not self._text_begins_command(cleaned) and memory.last_verb_id:
            if self._looks_like_scoped_noun(cleaned, source_noun_id, memory.last_verb_id):
                cleaned = "{} {}".format(memory.last_verb_id, cleaned)

        clauses = self._split_clauses(cleaned)
        commands: List[ParsedCommand] = []

        # Let pronouns in a compound line see objects mentioned earlier in that
        # same line, without committing that temporary context if execution fails.
        saved_targets = list(memory.last_targets)
        saved_verb = memory.last_verb_id
        try:
            for clause in clauses:
                command = self._parse_clause(clause, source_noun_id)
                commands.append(command)
                if command.is_valid:
                    memory.last_verb_id = command.verb_id
                    if command.direct_ids:
                        memory.last_targets = list(command.direct_ids)
                    elif command.indirect_id:
                        memory.last_targets = [command.indirect_id]
        finally:
            memory.last_targets = saved_targets
            memory.last_verb_id = saved_verb

        return ParseOutcome(commands=commands, handled=True)

    def remember_success(self, source_noun_id: str, command: ParsedCommand) -> None:
        memory = self._memory.setdefault(source_noun_id, _Memory())
        memory.last_command = command.raw
        memory.last_verb_id = command.verb_id
        if command.direct_ids:
            memory.last_targets = list(command.direct_ids)
        elif command.indirect_id:
            memory.last_targets = [command.indirect_id]

    def _parse_clause(self, clause: str, source_noun_id: str) -> ParsedCommand:
        command = ParsedCommand(raw=clause)
        tokens = self._tokens(clause)
        if not tokens:
            command.error = "I didn't catch a command there."
            return command

        direction = self._direction_from_tokens(tokens)
        if direction:
            verb = self._verb_by_phrase.get(direction)
            if verb:
                command.verb = verb
                command.verb_id = str(verb["id"])
                return command

        verb, consumed, correction = self._match_verb(tokens)
        if verb is None:
            guessed = self._guess_verb(tokens[0])
            if guessed:
                original, replacement, verb = guessed
                consumed = 1
                correction = (original, replacement)
            else:
                command.error = self._unknown_verb_message(tokens[0], source_noun_id)
                return command

        command.verb = verb
        command.verb_id = str(verb["id"])
        if correction:
            command.corrected_words.append(correction)

        remaining = tokens[consumed:]
        remaining = self._strip_leading_articles(remaining)
        remaining = self._strip_leading_object_preposition(command.verb_id, remaining)

        if not remaining:
            if command.verb_id == "look":
                command.direct_texts = ["$"]
                return command
            if self._verb_requires_object(command.verb):
                command.error = "What do you want to {}?".format(command.verb_id)
            return command

        direct_tokens, prep, indirect_tokens = self._divide_objects(remaining)
        command.preposition = prep
        command.indirect_text = self._phrase(self._strip_articles(indirect_tokens)) or None

        direct_groups = self._split_object_list(direct_tokens)
        if not direct_groups and indirect_tokens:
            direct_groups = [indirect_tokens]
            command.indirect_text = None
            command.preposition = None

        memory = self._memory.setdefault(source_noun_id, _Memory())
        for group in direct_groups:
            phrase = self._phrase(self._strip_articles(group))
            if not phrase:
                continue
            pronoun_ids = self._pronoun_ids(phrase, memory)
            if pronoun_ids is not None:
                if not pronoun_ids:
                    command.error = "I'm not sure what that pronoun refers to."
                    return command
                for noun_id in pronoun_ids:
                    noun = self._noun_by_id(noun_id)
                    if noun:
                        command.direct_ids.append(noun_id)
                        command.direct_texts.append(str(noun.get("short_desc", phrase)))
                continue

            if phrase in self.ALL_WORDS:
                all_nouns = self._nouns_for_all(source_noun_id, command.verb_id)
                if not all_nouns:
                    command.error = "There is nothing appropriate to {}.".format(command.verb_id)
                    return command
                for noun in all_nouns:
                    command.direct_ids.append(str(noun["id"]))
                    command.direct_texts.append(str(noun.get("short_desc", noun["id"])))
                continue

            resolution = self._resolve_noun(phrase, source_noun_id, command.verb_id)
            if isinstance(resolution, _AmbiguousNoun):
                memory.pending = _PendingClarification(
                    original_text=clause,
                    ambiguous_phrase=phrase,
                    candidate_ids=[str(noun["id"]) for noun in resolution.nouns],
                )
                choices = [str(noun.get("short_desc", noun["id"])) for noun in resolution.nouns]
                command.error = "Which do you mean: {}?".format(self._join_choices(choices))
                return command
            if isinstance(resolution, str):
                command.error = resolution
                return command
            noun, corrected_from = resolution
            command.direct_ids.append(str(noun["id"]))
            command.direct_texts.append(str(noun.get("short_desc", phrase)))
            if corrected_from:
                command.corrected_words.append((corrected_from, str(noun.get("short_desc", phrase))))

        if command.indirect_text:
            pronoun_ids = self._pronoun_ids(command.indirect_text, memory)
            if pronoun_ids:
                command.indirect_id = pronoun_ids[0]
            else:
                resolution = self._resolve_noun(
                    command.indirect_text,
                    source_noun_id,
                    command.verb_id,
                    indirect=True,
                )
                if isinstance(resolution, _AmbiguousNoun):
                    memory.pending = _PendingClarification(
                        original_text=clause,
                        ambiguous_phrase=command.indirect_text,
                        candidate_ids=[str(noun["id"]) for noun in resolution.nouns],
                    )
                    choices = [str(noun.get("short_desc", noun["id"])) for noun in resolution.nouns]
                    command.error = "Which do you mean: {}?".format(self._join_choices(choices))
                    return command
                if isinstance(resolution, str):
                    command.error = resolution
                    return command
                noun, corrected_from = resolution
                command.indirect_id = str(noun["id"])
                if corrected_from:
                    command.corrected_words.append(
                        (corrected_from, str(noun.get("short_desc", command.indirect_text)))
                    )

        return command

    def _match_verb(self, tokens: Sequence[str]):
        for phrase_tokens, verb in self._verb_phrases_by_length:
            length = len(phrase_tokens)
            if tuple(tokens[:length]) == phrase_tokens:
                return verb, length, None
        return None, 0, None

    def _guess_verb(self, token: str):
        best_phrase = None
        best_score = 0.0
        for phrase in self._verb_by_phrase:
            if " " in phrase:
                continue
            score = SequenceMatcher(None, token, phrase).ratio()
            if score > best_score:
                best_score = score
                best_phrase = phrase
        if best_phrase:
            same_initial = token[:1] == best_phrase[:1]
            conservative_match = best_score >= 0.82 or (same_initial and best_score >= 0.72)
            if conservative_match:
                return token, best_phrase, self._verb_by_phrase[best_phrase]
        return None

    def _resolve_noun(
        self,
        phrase: str,
        source_noun_id: str,
        verb_id: Optional[str] = None,
        indirect: bool = False,
    ):
        normalized = self._normalize_phrase(phrase)
        scoped = self._scoped_nouns(source_noun_id, verb_id, indirect)
        candidates: List[_Candidate] = []

        for noun, scope_rank in scoped:
            for noun_phrase in self._phrases_for_noun(noun):
                score = self._noun_match_score(normalized, noun_phrase)
                if score > 0:
                    candidates.append(_Candidate(noun, score, scope_rank, noun_phrase))

        if not candidates:
            global_matches = self._global_noun_suggestions(normalized)
            if global_matches:
                return "You don't see {} here. Did you mean {}?".format(
                    self._article_for(normalized) + normalized,
                    self._join_choices(global_matches[:3]),
                )
            return "You don't see {} here.".format(self._article_for(normalized) + normalized)

        candidates.sort(key=lambda item: (-item.score, item.scope_rank, len(item.matched_phrase)))
        best = candidates[0]
        tied = [
            item
            for item in candidates
            if abs(item.score - best.score) < 0.001 and item.scope_rank == best.scope_rank
        ]
        unique_tied = self._dedupe_nouns(item.noun for item in tied)
        if len(unique_tied) > 1:
            return _AmbiguousNoun(normalized, unique_tied)

        corrected_from = None
        exact_phrases = set(self._phrases_for_noun(best.noun))
        if normalized not in exact_phrases and best.score < 0.999:
            corrected_from = phrase
        return best.noun, corrected_from

    def _noun_match_score(self, query: str, candidate: str) -> float:
        if not query or not candidate:
            return 0.0
        if query == candidate:
            return 1.0

        query_tokens = query.split()
        candidate_tokens = candidate.split()
        if query_tokens == candidate_tokens[-len(query_tokens):]:
            return 0.97
        if all(token in candidate_tokens for token in query_tokens):
            return 0.93 - (0.01 * max(0, len(candidate_tokens) - len(query_tokens)))
        if candidate.startswith(query) and len(query) >= 3:
            return 0.90

        ratio = SequenceMatcher(None, query, candidate).ratio()
        threshold = 0.78 if len(query) >= 5 else 0.84
        return ratio * 0.86 if ratio >= threshold else 0.0

    def _scoped_nouns(
        self,
        source_noun_id: str,
        verb_id: Optional[str] = None,
        indirect: bool = False,
    ) -> List[Tuple[dict, int]]:
        source = self._noun_by_id(source_noun_id)
        inventory_ids = list(source.get("inventory", [])) if source else []
        room_ids: List[str] = []
        try:
            rooms = self.model.roomsContainingNounWithId(source_noun_id)
            if rooms:
                room_ids = list(rooms[0].get("obvious_nouns", []))
        except Exception:
            room_ids = []

        # Scope order is action-sensitive. TAKE prefers the room; DROP and a
        # secondary tool prefer inventory. This prevents a same-named carried
        # object from stealing commands aimed at an object in the room.
        if verb_id == "take" and not indirect:
            scope_groups = ((0, room_ids), (1, inventory_ids))
        else:
            scope_groups = ((0, inventory_ids), (1, room_ids))

        result: List[Tuple[dict, int]] = []
        seen: Set[str] = set()
        for rank, ids in scope_groups:
            for noun_id in ids:
                if noun_id == source_noun_id or noun_id in seen:
                    continue
                noun = self._noun_by_id(noun_id)
                if noun and str(noun.get("active", "true")).lower() != "false":
                    result.append((noun, rank))
                    seen.add(noun_id)

        if source and source_noun_id not in seen:
            result.append((source, 2))
        return result

    def _global_noun_suggestions(self, phrase: str) -> List[str]:
        scored: List[Tuple[float, str]] = []
        for noun in self._model_collection("nouns"):
            short_desc = self._normalize_phrase(str(noun.get("short_desc", "")))
            if not short_desc:
                continue
            score = SequenceMatcher(None, phrase, short_desc).ratio()
            if score >= 0.72:
                scored.append((score, str(noun.get("short_desc", noun.get("id", "object")))))
        scored.sort(reverse=True)
        return [text for _, text in scored]

    def _phrases_for_noun(self, noun: dict) -> Iterable[str]:
        values: List[str] = []
        short_desc = noun.get("short_desc")
        if short_desc:
            values.append(str(short_desc))
        for key in ("synonyms", "aliases", "names"):
            values.extend(str(value) for value in noun.get(key, []) or [])

        adjectives = [self._normalize_phrase(str(value)) for value in noun.get("adjectives", []) or []]
        noun_word = self._normalize_phrase(str(noun.get("noun", "")))
        if noun_word:
            values.append(noun_word)
            values.extend("{} {}".format(adj, noun_word) for adj in adjectives if adj)

        phrases: Set[str] = set()
        for value in values:
            normalized = self._normalize_phrase(value)
            if normalized:
                phrases.add(normalized)
                tokens = normalized.split()
                if len(tokens) > 1:
                    phrases.add(tokens[-1])
        return phrases

    def _split_clauses(self, text: str) -> List[str]:
        text = re.sub(r"\b(and\s+then|after\s+that|and\s+afterwards)\b", ";", text)
        text = re.sub(r"\bthen\b", ";", text)
        raw_parts = [part.strip() for part in re.split(r"[;.!?]+", text) if part.strip()]
        clauses: List[str] = []
        for part in raw_parts:
            clauses.extend(self._split_on_command_conjunctions(part))
        return clauses or [text]

    def _split_on_command_conjunctions(self, text: str) -> List[str]:
        tokens = self._tokens(text)
        if "and" not in tokens and "," not in tokens:
            return [text.strip()]

        parts: List[List[str]] = []
        current: List[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            is_command_boundary = (
                token in {"and", ","}
                and self._tokens_begin_command(tokens[index + 1 :])
            )
            if is_command_boundary:
                if current:
                    parts.append(current)
                current = []
            else:
                current.append(token)
            index += 1
        if current:
            parts.append(current)
        return [" ".join(part) for part in parts if part]

    def _tokens_begin_command(self, tokens: Sequence[str]) -> bool:
        if not tokens:
            return False
        if tokens[0] in self.REPEAT_WORDS:
            return True
        if self._direction_from_tokens(tokens):
            return True
        verb, _, _ = self._match_verb(tokens)
        return verb is not None

    def _direction_from_tokens(self, tokens: Sequence[str]) -> Optional[str]:
        if not tokens:
            return None
        first = self.DIRECTION_WORDS.get(tokens[0])
        if first and first in self._verb_by_phrase:
            return first
        if tokens[0] in self.DIRECTION_PREFIXES:
            remainder = [token for token in tokens[1:] if token not in {"to", "the", "toward", "towards"}]
            if remainder:
                direction = self.DIRECTION_WORDS.get(remainder[0])
                if direction and direction in self._verb_by_phrase:
                    return direction
        return None

    def _divide_objects(self, tokens: Sequence[str]):
        for index, token in enumerate(tokens):
            if token in self.INDIRECT_PREPOSITIONS and index > 0:
                return list(tokens[:index]), token, list(tokens[index + 1 :])
        return list(tokens), None, []

    def _split_object_list(self, tokens: Sequence[str]) -> List[List[str]]:
        if not tokens:
            return []
        groups: List[List[str]] = []
        current: List[str] = []
        for token in tokens:
            if token in {"and", ","}:
                if current:
                    groups.append(current)
                    current = []
            else:
                current.append(token)
        if current:
            groups.append(current)
        return groups

    def _pronoun_ids(self, phrase: str, memory: _Memory) -> Optional[List[str]]:
        normalized = self._normalize_phrase(phrase)
        if normalized not in self.PRONOUNS_SINGULAR and normalized not in self.PRONOUNS_PLURAL:
            return None
        if normalized in self.PRONOUNS_PLURAL:
            return list(memory.last_targets)
        return list(memory.last_targets[-1:])

    def _text_begins_command(self, text: str) -> bool:
        tokens = self._tokens(text)
        return self._tokens_begin_command(tokens)

    def _looks_like_scoped_noun(
        self,
        text: str,
        source_noun_id: str,
        verb_id: Optional[str],
    ) -> bool:
        resolution = self._resolve_noun(text, source_noun_id, verb_id)
        return not isinstance(resolution, str)

    def _apply_clarification(
        self,
        answer: str,
        pending: _PendingClarification,
    ) -> Optional[str]:
        normalized = self._normalize_phrase(answer)
        answer_tokens = [
            token for token in normalized.split()
            if token not in {"the", "a", "an", "one", "please"}
        ]
        normalized = " ".join(answer_tokens)

        ordinal_words = {
            "first": 0,
            "1": 0,
            "second": 1,
            "2": 1,
            "third": 2,
            "3": 2,
            "last": len(pending.candidate_ids) - 1,
        }
        if normalized in ordinal_words:
            index = ordinal_words[normalized]
            if 0 <= index < len(pending.candidate_ids):
                noun = self._noun_by_id(pending.candidate_ids[index])
                if noun:
                    replacement = str(noun.get("short_desc", noun["id"]))
                    pattern = re.compile(r"\b{}\b".format(re.escape(pending.ambiguous_phrase)))
                    rewritten, count = pattern.subn(replacement, pending.original_text, count=1)
                    return rewritten if count else None

        matches: List[Tuple[float, dict]] = []
        for noun_id in pending.candidate_ids:
            noun = self._noun_by_id(noun_id)
            if not noun:
                continue
            score = max(
                (self._noun_match_score(normalized, phrase) for phrase in self._phrases_for_noun(noun)),
                default=0.0,
            )
            # An adjective-only answer such as BRASS should still select
            # SMALL BRASS KEY from a KEY clarification.
            short_tokens = set(self._normalize_phrase(str(noun.get("short_desc", ""))).split())
            if normalized and set(normalized.split()).issubset(short_tokens):
                score = max(score, 0.96)
            if score > 0:
                matches.append((score, noun))

        if not matches:
            return None
        matches.sort(key=lambda item: -item[0])
        best_score = matches[0][0]
        winners = self._dedupe_nouns(
            noun for score, noun in matches if abs(score - best_score) < 0.001
        )
        if len(winners) != 1:
            return None

        replacement = str(winners[0].get("short_desc", winners[0]["id"]))
        pattern = re.compile(r"\b{}\b".format(re.escape(pending.ambiguous_phrase)))
        rewritten, count = pattern.subn(replacement, pending.original_text, count=1)
        return rewritten if count else None

    def _verb_requires_object(self, verb: Optional[dict]) -> bool:
        if not verb:
            return False
        explicit = verb.get("requires_object")
        if explicit is not None:
            return str(explicit).lower() in {"true", "1", "yes"}
        return str(verb.get("id", "")) in self.TRANSITIVE_DEFAULTS

    def _nouns_for_all(self, source_noun_id: str, verb_id: Optional[str]) -> List[dict]:
        nouns = []
        for noun, scope_rank in self._scoped_nouns(source_noun_id, verb_id):
            # ALL applies to the action's primary domain: room objects for TAKE,
            # inventory objects for DROP/USE. It never sweeps both at once.
            if scope_rank != 0 or noun.get("id") == source_noun_id:
                continue
            allowed = noun.get("allowed_verbs")
            if allowed is not None and verb_id not in (allowed or []):
                continue
            nouns.append(noun)
        return self._dedupe_nouns(nouns)

    def _unknown_verb_message(self, word: str, source_noun_id: str) -> str:
        suggestions: List[Tuple[float, str]] = []
        for phrase in self._verb_by_phrase:
            if " " in phrase:
                continue
            score = SequenceMatcher(None, word, phrase).ratio()
            if score >= 0.55:
                suggestions.append((score, phrase))
        suggestions.sort(reverse=True)
        if suggestions:
            choices = [phrase for _, phrase in suggestions[:3]]
            return "I don't know the verb '{}'. Did you mean {}?".format(
                word, self._join_choices(choices)
            )
        return "I don't know how to '{}'.".format(word)

    def _model_collection(self, name: str) -> List[dict]:
        """Return a map collection without assuming every test map is complete.

        Several of gkZerk's original unit tests construct ``ZerkModel({})`` or
        a noun-only map.  ZerkModel exposes collections through properties that
        index the underlying dictionary, so a normal ``getattr(..., [])`` still
        raises ``KeyError``.  The parser treats missing collections as empty.
        """
        try:
            value = getattr(self.model, name)
        except (AttributeError, KeyError, TypeError):
            return []
        return list(value or [])

    def _noun_by_id(self, noun_id: str) -> Optional[dict]:
        try:
            return self.model.nounWithId(noun_id)
        except Exception:
            for noun in self._model_collection("nouns"):
                if noun.get("id") == noun_id:
                    return noun
        return None

    def _strip_leading_object_preposition(self, verb_id: str, tokens: Sequence[str]) -> List[str]:
        if not tokens:
            return []
        allowed = set(self.LEADING_OBJECT_PREPOSITIONS.get(verb_id, set()))
        if verb_id == "look":
            allowed.add("at")
        result = list(tokens)
        while result and result[0] in allowed:
            result.pop(0)
        return result

    def _clean_input(self, text: str) -> str:
        text = unicodedata.normalize("NFKC", str(text or ""))
        text = text.replace("’", "'").replace("`", "'").lower().strip()
        text = re.sub(r"\s+", " ", text)
        text = re.sub(r"^please,\s*", "", text)
        changed = True
        while changed:
            changed = False
            for prefix in sorted(self.POLITE_PREFIXES, key=len, reverse=True):
                if text.startswith(prefix):
                    text = text[len(prefix) :].strip()
                    changed = True
                    break
        text = re.sub(r"(?:,?\s+please)$", "", text).strip()
        return text

    def _tokens(self, text: str) -> List[str]:
        prepared = re.sub(r"[,]+", " , ", text)
        return _TOKEN_RE.findall(prepared)

    def _phrase(self, tokens: Sequence[str]) -> str:
        return self._normalize_phrase(" ".join(tokens))

    def _normalize_phrase(self, text: str) -> str:
        return " ".join(_WORD_RE.findall(unicodedata.normalize("NFKC", text.lower())))

    def _strip_leading_articles(self, tokens: Sequence[str]) -> List[str]:
        result = list(tokens)
        while result and result[0] in self.ARTICLES:
            result.pop(0)
        return result

    def _strip_articles(self, tokens: Sequence[str]) -> List[str]:
        return [token for token in tokens if token not in self.ARTICLES and token != ","]

    def _dedupe_nouns(self, nouns: Iterable[dict]) -> List[dict]:
        result = []
        seen = set()
        for noun in nouns:
            noun_id = noun.get("id")
            if noun_id not in seen:
                result.append(noun)
                seen.add(noun_id)
        return result

    def _join_choices(self, choices: Sequence[str]) -> str:
        choices = ["'{}'".format(choice) for choice in choices]
        if not choices:
            return "something else"
        if len(choices) == 1:
            return choices[0]
        if len(choices) == 2:
            return "{} or {}".format(choices[0], choices[1])
        return "{}, or {}".format(", ".join(choices[:-1]), choices[-1])

    def _article_for(self, word: str) -> str:
        return "an " if word[:1] in "aeiou" else "a "

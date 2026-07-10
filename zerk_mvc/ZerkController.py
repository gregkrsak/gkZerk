# Filename: ZerkController.py
# Project author: Greg M. Krsak
# License: MIT
# Contact: greg.krsak@gmail.com

"""MVC controller and command execution for gkZerk."""

from __future__ import annotations

from zerk_mvc.ZerkParser import ParsedCommand, ZerkParser


CONTROLLER_BUILD = "2026-07-09-hotfix-3"


class ZerkController:
    def __init__(self, inputStream, model):
        self.input = inputStream
        self.model = model
        self.parser = ZerkParser(model)

    def gameStateForUserWithId(self, userId):
        return self.model.gameStateForNounWithId(userId)

    def setGameStateForUserWithId(self, gameState, userId):
        self.model.setGameStateForNounWithId(gameState, userId)

    def connectUser(self, user):
        self.model.connectUser(user)

    def disconnectUser(self, user):
        self.model.disconnectUserWithId(user.data['id'])

    def waitForInput(self):
        return self.input.readline()

    def preprocessedBeforeTurnTriggerForNoun(self, noun):
        return self.model.preprocessedTriggerForNoun('before_each_turn', noun)

    def preprocessedAfterTurnTriggerForNoun(self, noun):
        return self.model.preprocessedTriggerForNoun('after_each_turn', noun)

    def parseCommandFromNounWithId(self, commandString, sourceNounId):
        """Parse and execute one line of player input.

        The public method name is unchanged, so ZerkUser and the main game loop
        do not need to know that the parser has been replaced.
        """
        outcome = self.parser.parse(commandString, sourceNounId)
        executed_any = False

        for command in outcome.commands:
            if command.error:
                self._notify(sourceNounId, command.error)
                continue

            if command.corrected_words:
                corrections = ", ".join(
                    "'{}' as '{}'".format(old, new)
                    for old, new in command.corrected_words
                )
                self._notify(sourceNounId, "(Interpreting {}.)".format(corrections))

            commands_to_run = self._expand_direct_objects(command)
            for atomic in commands_to_run:
                if not self._verb_allowed_for_target(atomic, sourceNounId):
                    continue
                if self._execute(atomic, sourceNounId):
                    self._increment_turns(sourceNounId)
                    self.parser.remember_success(sourceNounId, atomic)
                    executed_any = True

        return outcome.handled or executed_any

    def runScript(self, script):
        self.model.execPythonString(script)

    # Compatibility shims for older tests and callers.
    def parseComplexCommand(self, commandString, sourceNounId):
        return self.parseCommandFromNounWithId(commandString, sourceNounId)

    def parseSimpleCommand(self, commandString, sourceNounId):
        return self.parseCommandFromNounWithId(commandString, sourceNounId)

    def handlePrepositions(self, commandString, sourceNounId):
        return self.parseCommandFromNounWithId(commandString, sourceNounId)

    def handleContextualCommands(self, commandString, sourceNounId):
        return self.parseCommandFromNounWithId(commandString, sourceNounId)

    def suggestCommand(self, commandString, sourceNounId):
        outcome = self.parser.parse(commandString, sourceNounId)
        for command in outcome.commands:
            if command.error:
                self._notify(sourceNounId, command.error)
        return True

    def _expand_direct_objects(self, command):
        if len(command.direct_ids) <= 1:
            return [command]

        expanded = []
        for noun_id, noun_text in zip(command.direct_ids, command.direct_texts):
            expanded.append(
                ParsedCommand(
                    raw=command.raw,
                    verb_id=command.verb_id,
                    verb=command.verb,
                    direct_texts=[noun_text],
                    direct_ids=[noun_id],
                    indirect_text=command.indirect_text,
                    indirect_id=command.indirect_id,
                    preposition=command.preposition,
                )
            )
        return expanded

    def _execute(self, command, sourceNounId):
        verb = command.verb
        if verb is None:
            return False

        target_id = command.direct_ids[0] if command.direct_ids else None
        if command.direct_texts:
            noun_string = command.direct_texts[0]
        elif command.verb_id == 'look':
            noun_string = '$'
        else:
            noun_string = None

        script = verb.get('immediately', '')
        script_verb_id = self._script_verb_id(command, sourceNounId)

        # Existing maps can ignore this. New maps may inspect it from their
        # Python scripts as self.command_context, which exposes the secondary
        # object that the original five-argument script API had no place for.
        self.model.command_context = {
            'raw': command.raw,
            'source_id': sourceNounId,
            'verb_id': command.verb_id,
            'script_verb_id': script_verb_id,
            'direct_id': target_id,
            'direct_text': noun_string,
            'preposition': command.preposition,
            'indirect_id': command.indirect_id,
            'indirect_text': command.indirect_text,
        }

        try:
            return bool(
                self.model.execPythonString(
                    script,
                    sourceNounId,
                    script_verb_id,
                    target_id,
                    noun_string,
                )
            )
        except TypeError:
            # Older model revisions accepted only an already-expanded string.
            expanded = self.model.expandSpecialVariablesInString(
                script,
                sourceNounId,
                script_verb_id,
                target_id,
                noun_string,
            )
            return bool(self.model.execPythonString(expanded))
        except Exception as error:
            self._notify(
                sourceNounId,
                "That command made sense, but the action failed: {}".format(error),
            )
            return False

    def _script_verb_id(self, command, sourceNounId):
        """Return the verb token expected by the loaded map's script.

        The bundled maps define direction verbs canonically (``down``) but
        store exits with compact keys (``exit_d``).  Movement scripts insert
        ``${VERB_ID}`` directly into ``moveNounWithIdThroughExit``, so passing
        the canonical word makes every move fail.  Resolve the command to the
        exit token actually used by the current room while keeping the parser's
        canonical verb ID for memory and diagnostics.
        """
        verb_id = command.verb_id
        if verb_id not in set(ZerkParser.DIRECTION_WORDS.values()):
            return verb_id

        room = None
        try:
            rooms = self.model.roomsContainingNounWithId(sourceNounId)
            if rooms:
                room = rooms[0]
        except Exception:
            room = None

        candidates = []

        # Prefer aliases declared by the map.  In tutorial-map.json these are
        # n/s/e/w/u/d, exactly matching the room's exit_* keys.
        for value in (command.verb or {}).get('synonyms', []) or []:
            token = str(value).strip().lower()
            if token and ZerkParser.DIRECTION_WORDS.get(token, token) == verb_id:
                candidates.append(token)

        # Add built-in equivalents so a map does not have to declare aliases.
        for token, canonical in ZerkParser.DIRECTION_WORDS.items():
            if canonical == verb_id:
                candidates.append(token)
        candidates.append(str(verb_id))

        unique_candidates = []
        for candidate in candidates:
            if candidate not in unique_candidates:
                unique_candidates.append(candidate)

        if room is not None:
            obvious = {
                part.strip().lower()
                for part in str(room.get('obvious_exits', '')).split(',')
                if part.strip()
            }
            for candidate in unique_candidates:
                if candidate in obvious or 'exit_' + candidate in room:
                    return candidate

        # Without room metadata, preserve the controller's historical contract
        # and pass the canonical verb ID.  A map-specific alias is used only
        # when the current room proves that it is the actual exit key.
        return verb_id

    def _verb_allowed_for_target(self, command, sourceNounId):
        if not command.direct_ids:
            return True
        if command.verb_id in ZerkParser.META_VERBS:
            return True

        target = self.model.nounWithId(command.direct_ids[0])
        if not target or 'allowed_verbs' not in target:
            return True

        allowed = target.get('allowed_verbs') or []
        if command.verb_id in allowed:
            return True

        short_desc = target.get('short_desc', 'that')
        self._notify(
            sourceNounId,
            "You can't {} the {}.".format(command.verb_id, short_desc),
        )
        return False

    def _increment_turns(self, sourceNounId):
        noun = self.model.nounWithId(sourceNounId)
        if not noun or 'turns_taken' not in noun:
            return
        try:
            noun['turns_taken'] = str(int(noun['turns_taken']) + 1)
        except (TypeError, ValueError):
            noun['turns_taken'] = '1'

    def _notify(self, sourceNounId, message):
        try:
            noun = self.model.nounWithId(sourceNounId)
            if self.model.sendNotificationToNoun(message, noun):
                return
        except Exception:
            pass
        print('\n' + message)

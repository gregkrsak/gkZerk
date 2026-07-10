import io
import unittest

from zerk_mvc.ZerkController import ZerkController
from zerk_mvc.ZerkParser import ZerkParser


class FakeModel:
    def __init__(self):
        self.verbs = [
            {"id": "north", "synonyms": ["n"], "immediately": "north_script"},
            {"id": "south", "synonyms": ["s"], "immediately": "south_script"},
            {"id": "take", "synonyms": ["get"], "immediately": "take_script"},
            {"id": "drop", "synonyms": ["discard"], "immediately": "drop_script"},
            {"id": "use", "synonyms": ["activate"], "immediately": "use_script"},
            {"id": "kill", "synonyms": ["attack"], "immediately": "kill_script"},
            {"id": "look", "synonyms": ["view"], "immediately": "look_script"},
            {"id": "inventory", "synonyms": [], "immediately": "inventory_script"},
            {"id": "quit", "synonyms": [], "immediately": "quit_script"},
            {"id": "flee", "synonyms": ["escape"], "immediately": "flee_script"},
        ]
        self.nouns = [
            {
                "id": "player_001",
                "short_desc": "player",
                "inventory": ["iron_key_001"],
                "turns_taken": "0",
                "active": "true",
                "playable": "true",
                "connected": "true",
                "notifications": [],
            },
            {
                "id": "lantern_001",
                "short_desc": "brass lantern",
                "aliases": ["lamp"],
                "allowed_verbs": ["take", "drop", "use"],
                "active": "true",
            },
            {
                "id": "knife_001",
                "short_desc": "sharp knife",
                "allowed_verbs": ["take", "drop", "use", "kill"],
                "active": "true",
            },
            {
                "id": "brass_key_001",
                "short_desc": "small brass key",
                "aliases": ["brass key"],
                "allowed_verbs": ["take", "drop", "use"],
                "active": "true",
            },
            {
                "id": "iron_key_001",
                "short_desc": "heavy iron key",
                "aliases": ["iron key"],
                "allowed_verbs": ["take", "drop", "use"],
                "active": "true",
            },
            {
                "id": "thief_001",
                "short_desc": "sneering thief",
                "allowed_verbs": ["kill", "look"],
                "active": "true",
            },
            {
                "id": "fireplace_001",
                "short_desc": "stone fireplace",
                "allowed_verbs": ["look", "use"],
                "active": "true",
            },
            {
                "id": "pillow_001",
                "short_desc": "soft pillow",
                "allowed_verbs": ["take", "drop"],
                "active": "true",
            },
        ]
        self.room = {
            "id": "room_001",
            "obvious_nouns": [
                "player_001",
                "lantern_001",
                "knife_001",
                "brass_key_001",
                "thief_001",
                "fireplace_001",
            ],
        }
        self.executed = []
        self.command_context = None

    def nounWithId(self, noun_id):
        return next((noun for noun in self.nouns if noun["id"] == noun_id), None)

    def roomsContainingNounWithId(self, noun_id):
        return [self.room] if noun_id in self.room["obvious_nouns"] else []

    def execPythonString(self, script, source=None, verb=None, target=None, noun_string=None):
        self.executed.append((script, source, verb, target, noun_string))
        return True

    def expandSpecialVariablesInString(self, script, source, verb, target, noun_string):
        return script

    def sendNotificationToNoun(self, message, noun):
        noun["notifications"].append(message)
        return True

    def gameStateForNounWithId(self, noun_id):
        return "playing"

    def setGameStateForNounWithId(self, state, noun_id):
        return None

    def connectUser(self, user):
        return None

    def disconnectUserWithId(self, noun_id):
        return None

    def preprocessedTriggerForNoun(self, trigger, noun):
        return ""


class SmartParserTests(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        self.controller = ZerkController(io.StringIO(""), self.model)
        self.parser = self.controller.parser
        self.player = "player_001"

    def execute(self, text):
        self.controller.parseCommandFromNounWithId(text, self.player)
        return self.model.executed

    def test_polite_multiword_command_and_alias(self):
        self.execute("Could you please pick up the brass lantern?")
        self.assertEqual("take", self.model.executed[-1][2])
        self.assertEqual("lantern_001", self.model.executed[-1][3])

    def test_direction_with_natural_language_prefix(self):
        self.execute("go north")
        self.assertEqual("north", self.model.executed[-1][2])
        self.assertIsNone(self.model.executed[-1][3])

    def test_look_at_multiword_noun(self):
        self.execute("look at the stone fireplace")
        self.assertEqual("look", self.model.executed[-1][2])
        self.assertEqual("fireplace_001", self.model.executed[-1][3])

    def test_same_verb_multiple_objects(self):
        self.execute("take the lantern, knife, and brass key")
        self.assertEqual(3, len(self.model.executed))
        self.assertEqual(
            ["lantern_001", "knife_001", "brass_key_001"],
            [entry[3] for entry in self.model.executed],
        )

    def test_comma_can_separate_full_commands(self):
        self.execute("take lantern, north")
        self.assertEqual(["take", "north"], [entry[2] for entry in self.model.executed])

    def test_multiple_commands_and_pronoun_in_one_line(self):
        self.execute("take the lantern and then drop it")
        self.assertEqual(["take", "drop"], [entry[2] for entry in self.model.executed])
        self.assertEqual(["lantern_001", "lantern_001"], [entry[3] for entry in self.model.executed])

    def test_pronoun_across_turns(self):
        self.execute("look at the thief")
        self.execute("kill him")
        self.assertEqual("thief_001", self.model.executed[-1][3])

    def test_repeat_command(self):
        self.execute("look at the lantern")
        self.execute("again")
        self.assertEqual(self.model.executed[-2][2:], self.model.executed[-1][2:])

    def test_classic_ellipsis_reuses_last_verb(self):
        self.execute("take lantern")
        self.execute("knife")
        self.assertEqual("take", self.model.executed[-1][2])
        self.assertEqual("knife_001", self.model.executed[-1][3])

    def test_typo_recovery_for_verb_and_noun(self):
        self.execute("tkae lanten")
        self.assertEqual("take", self.model.executed[-1][2])
        self.assertEqual("lantern_001", self.model.executed[-1][3])
        notices = self.model.nounWithId(self.player)["notifications"]
        self.assertTrue(any("Interpreting" in notice for notice in notices))

    def test_ambiguity_and_followup_clarification(self):
        # Put both keys in the room so "take key" has two equally scoped matches.
        self.model.room["obvious_nouns"].append("iron_key_001")
        self.model.nounWithId(self.player)["inventory"].remove("iron_key_001")
        self.execute("take key")
        self.assertEqual([], self.model.executed)
        self.assertIn("Which do you mean", self.model.nounWithId(self.player)["notifications"][-1])
        self.execute("brass")
        self.assertEqual("brass_key_001", self.model.executed[-1][3])

    def test_ambiguity_accepts_ordinal_clarification(self):
        self.model.room["obvious_nouns"].append("iron_key_001")
        self.model.nounWithId(self.player)["inventory"].remove("iron_key_001")
        self.execute("take key")
        self.execute("the first one")
        self.assertEqual("brass_key_001", self.model.executed[-1][3])

    def test_new_command_cancels_pending_clarification(self):
        self.model.room["obvious_nouns"].append("iron_key_001")
        self.model.nounWithId(self.player)["inventory"].remove("iron_key_001")
        self.execute("take key")
        self.execute("north")
        self.assertEqual("north", self.model.executed[-1][2])

    def test_action_sensitive_scope_take_prefers_room(self):
        # A carried iron key and a room brass key share the word "key".
        self.execute("take key")
        self.assertEqual("brass_key_001", self.model.executed[-1][3])

    def test_action_sensitive_scope_use_prefers_inventory(self):
        self.execute("use key")
        self.assertEqual("iron_key_001", self.model.executed[-1][3])

    def test_indirect_object_is_parsed(self):
        outcome = self.parser.parse("kill the thief with the knife", self.player)
        command = outcome.commands[0]
        self.assertEqual("thief_001", command.direct_ids[0])
        self.assertEqual("knife_001", command.indirect_id)
        self.assertEqual("with", command.preposition)

    def test_indirect_object_is_exposed_to_map_scripts(self):
        self.execute("kill thief with knife")
        self.assertEqual("thief_001", self.model.command_context["direct_id"])
        self.assertEqual("knife_001", self.model.command_context["indirect_id"])
        self.assertEqual("with", self.model.command_context["preposition"])

    def test_take_all_uses_scope_and_allowed_verbs(self):
        self.execute("take everything")
        targets = {entry[3] for entry in self.model.executed}
        self.assertEqual({"lantern_001", "knife_001", "brass_key_001"}, targets)

    def test_out_of_scope_object_is_not_selected_globally(self):
        self.execute("take pillow")
        self.assertEqual([], self.model.executed)
        notice = self.model.nounWithId(self.player)["notifications"][-1]
        self.assertIn("don't see", notice)

    def test_disallowed_verb_is_rejected_before_script(self):
        self.execute("take fireplace")
        self.assertEqual([], self.model.executed)
        self.assertIn("can't take", self.model.nounWithId(self.player)["notifications"][-1])

    def test_missing_required_object_gets_specific_prompt(self):
        self.execute("take")
        self.assertEqual([], self.model.executed)
        self.assertEqual(
            "What do you want to take?",
            self.model.nounWithId(self.player)["notifications"][-1],
        )

    def test_unknown_verb_suggests_close_match(self):
        self.execute("took lantern")
        self.assertEqual([], self.model.executed)
        self.assertIn("Did you mean", self.model.nounWithId(self.player)["notifications"][-1])

    def test_turns_increment_only_for_executed_actions(self):
        self.execute("take fireplace")
        self.assertEqual("0", self.model.nounWithId(self.player)["turns_taken"])
        self.execute("look")
        self.assertEqual("1", self.model.nounWithId(self.player)["turns_taken"])


if __name__ == "__main__":
    unittest.main()

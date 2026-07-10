import io
import unittest

from zerk_mvc.ZerkController import ZerkController


class SparseLegacyModel:
    """Mimics ZerkModel({}), used by the original controller unit test."""

    def __init__(self):
        self._map = {}

    @property
    def verbs(self):
        return self._map["verbs"]

    @property
    def nouns(self):
        return self._map["nouns"]


class DirectionIntegrationModel:
    """Small executable model matching tutorial-map.json's direction contract."""

    def __init__(self, full_word_exit=False):
        exit_token = "down" if full_word_exit else "d"
        self.verbs = [
            {"id": "down", "synonyms": ["d"], "immediately": "script_007"},
        ]
        self.scripts = {
            "script_007": "self.moveNounWithIdThroughExit('${SOURCE_NOUN_ID}', '${VERB_ID}')",
        }
        self.nouns = [
            {
                "id": "player_001",
                "short_desc": "player",
                "inventory": [],
                "turns_taken": "0",
                "active": "true",
                "playable": "true",
                "connected": "true",
                "notifications": [],
            }
        ]
        self.rooms = [
            {
                "id": "room_001",
                "obvious_nouns": ["player_001"],
                "obvious_exits": exit_token,
                "exit_" + exit_token: "room_002",
            },
            {
                "id": "room_002",
                "obvious_nouns": [],
                "obvious_exits": "",
            },
        ]
        self.command_context = None

    def nounWithId(self, noun_id):
        return next((noun for noun in self.nouns if noun["id"] == noun_id), None)

    def roomWithId(self, room_id):
        return next((room for room in self.rooms if room["id"] == room_id), None)

    def roomsContainingNounWithId(self, noun_id):
        return [room for room in self.rooms if noun_id in room["obvious_nouns"]]

    def moveNounWithIdThroughExit(self, noun_id, exit_dir):
        room = self.roomsContainingNounWithId(noun_id)[0]
        key = "exit_" + exit_dir
        if key not in room:
            self.sendNotificationToNoun("You can't go that way.", self.nounWithId(noun_id))
            return False
        room["obvious_nouns"].remove(noun_id)
        self.roomWithId(room[key])["obvious_nouns"].append(noun_id)
        return True

    def expandSpecialVariablesInString(self, script, source, verb, target, noun_string):
        if script is None:
            return None
        script = script.replace("${SOURCE_NOUN_ID}", str(source))
        script = script.replace("${VERB_ID}", str(verb))
        if target is not None:
            script = script.replace("${TARGET_NOUN_ID}", str(target))
        if noun_string is not None:
            script = script.replace("${TARGET_NOUN_STRING}", str(noun_string))
        return script

    def execPythonString(self, script, source=None, verb=None, target=None, noun_string=None):
        if script.startswith("script_"):
            script = self.scripts[script]
        script = self.expandSpecialVariablesInString(script, source, verb, target, noun_string)
        exec(script, {"self": self})
        return True

    def sendNotificationToNoun(self, message, noun):
        noun["notifications"].append(message)
        return True


class LegacyCompatibilityTests(unittest.TestCase):
    def test_controller_constructs_with_empty_legacy_map(self):
        controller = ZerkController(io.StringIO("mock input"), SparseLegacyModel())
        self.assertEqual("mock input", controller.waitForInput())

    def test_tutorial_style_short_exit_moves_for_all_common_phrasings(self):
        for command in ("d", "down", "go down", "walk down"):
            with self.subTest(command=command):
                model = DirectionIntegrationModel()
                controller = ZerkController(io.StringIO(""), model)
                controller.parseCommandFromNounWithId(command, "player_001")
                self.assertEqual("room_002", model.roomsContainingNounWithId("player_001")[0]["id"])
                self.assertEqual("d", model.command_context["script_verb_id"])

    def test_full_word_exit_key_is_also_supported(self):
        model = DirectionIntegrationModel(full_word_exit=True)
        controller = ZerkController(io.StringIO(""), model)
        controller.parseCommandFromNounWithId("go down", "player_001")
        self.assertEqual("room_002", model.roomsContainingNounWithId("player_001")[0]["id"])
        self.assertEqual("down", model.command_context["script_verb_id"])


if __name__ == "__main__":
    unittest.main()

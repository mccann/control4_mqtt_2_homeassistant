"""Exercise Control4 blind discovery and bidirectional MQTT covers with a mocked C4 API.

Run from the project directory with: python tests/cover_test.py
Requires lupa, like the other Python tests.
"""
import json
import itertools
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from lupa import LuaRuntime

DRIVER = Path(__file__).resolve().parent.parent / "driver.lua"

MOCK = r'''
Properties = {["Debug Mode"] = "Off"}
mock = {
    names = {[501] = "Bedroom Shade", [502] = "Kitchen Shade", [503] = "Patio Shade"},
    blinds = {[501] = {}, [502] = {}, [503] = {}},
    vars = {
        [501] = {[1001] = "1", [1004] = "10"},
        [502] = {[1000] = "1"},
        [503] = {[1004] = "4"}
    },
    setup = {
        [501] = "<blind_setup><can_stop_click>true</can_stop_click><has_level>true</has_level><level_discrete_control>true</level_discrete_control><level_closed>10</level_closed><level_open>30</level_open><level_unknown>99</level_unknown></blind_setup>",
        [502] = "<blind_setup></blind_setup>",
        [503] = "<blind_setup><has_level>true</has_level><level_discrete_control>false</level_discrete_control><level_closed>0</level_closed><level_open>8</level_open></blind_setup>"
    },
    listeners = {}, commands = {}, published = {}, persist = {}, requests = {}
}
C4 = setmetatable({}, {__index = function() return function() end end})
function C4:GetDevicesByC4iName(name)
    if name == "blind.c4i" then return mock.blinds end
    return {}
end
function C4:GetDevices() return mock.blinds end
function C4:GetDeviceDisplayName(id) return mock.names[id] end
function C4:GetDeviceVariable(id, var)
    return mock.vars[id] and mock.vars[id][var]
end
function C4:SendUIRequest(id, command)
    table.insert(mock.requests, {id = id, command = command})
    if command == "GET_SETUP" then return mock.setup[id] end
end
function C4:RegisterVariableListener(id, var) mock.listeners[id .. ":" .. var] = true end
function C4:UnregisterVariableListener(id, var) mock.listeners[id .. ":" .. var] = nil end
function C4:SendToDevice(id, command, params)
    table.insert(mock.commands, {id = id, command = command, params = params or {}})
end
function C4:PersistSetValue(key, value) mock.persist[key] = value end
function C4:PersistGetValue(key) return mock.persist[key] end
'''


class CoverTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)

        def parse_xml(_c4, xml):
            """Return the documented Control4 node fields using Python's XML parser."""
            try:
                root = ET.fromstring(xml)
            except (ET.ParseError, TypeError):
                return None

            def node(element):
                return self.lua.table_from({
                    "Name": element.tag,
                    "Value": element.text or "",
                    "Attributes": self.lua.table_from(element.attrib),
                    "ChildNodes": self.lua.table_from([node(child) for child in element]),
                })

            return node(root)

        self.lua.execute(MOCK)
        self.lua.globals().C4["ParseXml"] = parse_xml
        self.lua.execute(
            DRIVER.read_text(encoding="utf-8")
            + "\nfunction testConnect() gMQTTConnected = true end"
        )
        self.lua.execute("""
            function PublishMQTT(topic, payload, qos, retain)
                mock.published[topic] = {payload = payload, qos = qos, retain = retain}
                return true
            end
            testConnect()
            assert(DiscoverAllDevices("COVER"))
        """)
        self.g = self.lua.globals()
        self.mock = self.g.mock

    def message(self, cover, suffix):
        entry = self.mock.published[f"homeassistant/cover/control4_{cover}/{suffix}"]
        return entry.payload if entry else None

    def config(self, cover):
        return json.loads(self.message(cover, "config"))

    def command(self, cover, suffix, payload):
        self.g.HandleMQTTCommand(f"homeassistant/cover/control4_{cover}/{suffix}", payload)

    def test_discovery_and_capabilities(self):
        self.assertEqual(sorted(self.g.GetMonitoredList("COVER").values()), [501, 502, 503])
        self.assertTrue(self.mock.listeners["501:1004"])
        config = self.config(501)
        self.assertEqual(config["unique_id"], "control4_cover_501")
        self.assertEqual(config["payload_stop"], "STOP")
        self.assertEqual(config["set_position_topic"], "homeassistant/cover/control4_501/position/set")
        self.assertEqual(config["availability_topic"], "control4/bridge/status")
        self.assertNotIn("set_position_topic", self.config(502))
        self.assertNotIn("payload_stop", self.config(502))
        self.assertIn("position_topic", self.config(503))
        self.assertNotIn("set_position_topic", self.config(503))
        self.assertTrue(self.mock.published["homeassistant/cover/control4_501/config"].retain)

    def test_state_and_position_updates(self):
        self.assertEqual(self.message(501, "state"), "closed")
        self.assertEqual(self.message(501, "position"), "0")
        self.mock.vars[501] = self.lua.eval('{[1004] = "20", [1008] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1004, "20")
        self.assertEqual(self.message(501, "state"), "opening")
        self.assertEqual(self.message(501, "position"), "50")
        self.mock.vars[501] = self.lua.eval('{[1004] = "25", [1009] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1009, "1")
        self.assertEqual(self.message(501, "state"), "closing")
        self.assertEqual(self.message(501, "position"), "75")
        self.mock.vars[501] = self.lua.eval('{[1004] = "30", [1003] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1003, "1")
        self.assertEqual(self.message(501, "state"), "open")
        self.assertEqual(self.message(501, "position"), "100")

    def test_observed_close_and_open_state_sequences(self):
        """Without a target, movement direction supplies the assumed endpoint."""
        self.lua.execute("""
            mock.stateHistory = {}
            local publish = PublishMQTT
            function PublishMQTT(topic, payload, qos, retain)
                if topic == "homeassistant/cover/control4_501/state" then
                    table.insert(mock.stateHistory, payload)
                end
                return publish(topic, payload, qos, retain)
            end
        """)

        def report(values, variable):
            self.mock.vars[501] = self.lua.table_from(values)
            self.g.OnWatchedVariableChanged(501, variable, str(values[variable]))

        def transitions():
            states = []
            for state in self.mock.stateHistory.values():
                if not states or states[-1] != state:
                    states.append(state)
            return states

        # Setup range is 10–30, so level 16 represents 30% open.
        report({1004: "16"}, 1004)
        report({1004: "16", 1009: "1"}, 1009)
        # Closing clears before the closed flag and final level arrive.
        report({1004: "16", 1009: "0"}, 1009)
        self.assertEqual(self.message(501, "state"), "closed")
        report({1004: "10", 1001: "1"}, 1001)
        self.assertEqual(transitions(), ["open", "closing", "closed"])

        self.mock.stateHistory = self.lua.table()
        report({1004: "16"}, 1004)
        report({1004: "16", 1008: "1"}, 1008)
        # Clearing opening at a non-closed level already resolves to open.
        report({1004: "30", 1008: "0", 1000: "1"}, 1008)
        self.assertEqual(transitions(), ["open", "opening", "open"])

    def test_cover_endpoint_report_orderings(self):
        """Exercise every ordering of the final movement, level and endpoint reports."""
        for direction, initial, updates, moving, final in [
            ("close", {1004: "16", 1009: "1"},
             [(1004, "10"), (1001, "1"), (1009, "0")], "closing", "closed"),
            ("open", {1004: "16", 1008: "1"},
             [(1004, "30"), (1000, "1"), (1008, "0")], "opening", "open"),
        ]:
            for order in itertools.permutations(updates):
                with self.subTest(direction=direction, order=order):
                    values = dict(initial)
                    self.mock.vars[501] = self.lua.table_from(values)
                    self.g.OnWatchedVariableChanged(501, next(iter(values)), "1")
                    states = [self.message(501, "state")]
                    for variable, value in order:
                        values[variable] = value
                        self.mock.vars[501] = self.lua.table_from(values)
                        self.g.OnWatchedVariableChanged(501, variable, value)
                        state = self.message(501, "state")
                        if state != states[-1]:
                            states.append(state)

                    self.assertEqual(states, [moving, final])
                    self.assertEqual(self.message(501, "state"), final)

    def test_cover_stopping_partway_and_resuming(self):
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1009] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1009, "1")
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1009] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1009, "0")
        self.assertEqual(self.message(501, "state"), "closed")
        # A new movement is published immediately.
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1008] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1008, "1")
        self.assertEqual(self.message(501, "state"), "opening")
        # New position feedback can correct an assumed endpoint.
        self.mock.vars[501] = self.lua.eval('{[1004] = "20", [1008] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1008, "0")
        self.assertEqual(self.message(501, "state"), "open")
        self.assertEqual(self.message(501, "position"), "50")

    def test_commanded_targets_resolve_state_without_inventing_position(self):
        for command, motion_var, endpoint_var, endpoint, moving, final in [
            ("CLOSE", 1009, 1001, "10", "closing", "closed"),
            ("OPEN", 1008, 1003, "30", "opening", "open"),
        ]:
            for order in itertools.permutations(
                [(1004, endpoint), (endpoint_var, "1"), (motion_var, "0")]
            ):
                with self.subTest(command=command, order=order):
                    self.command(501, "set", command)
                    values = {1004: "16", motion_var: "1"}
                    self.mock.vars[501] = self.lua.table_from(values)
                    self.g.OnWatchedVariableChanged(501, motion_var, "1")
                    self.assertEqual(self.message(501, "state"), moving)
                    for variable, value in order:
                        values[variable] = value
                        self.mock.vars[501] = self.lua.table_from(values)
                        self.g.OnWatchedVariableChanged(501, variable, value)
                        expected = moving if values[motion_var] == "1" and values.get(endpoint_var) != "1" else final
                        self.assertEqual(self.message(501, "state"), expected)
                        expected_position = str(round((int(values[1004]) - 10) * 5))
                        self.assertEqual(self.message(501, "position"), expected_position)

    def test_stop_discards_target_and_uses_reported_position(self):
        self.command(501, "set", "CLOSE")
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1009] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1009, "1")
        self.command(501, "set", "STOP")
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1009] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1009, "0")
        self.assertEqual(self.message(501, "state"), "open")
        self.assertEqual(self.message(501, "position"), "30")

    def test_proxy_target_resolves_external_movement(self):
        # No MQTT command was sent. Control4 supplies the target.
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1005] = "10", [1009] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1009, "1")
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1005] = "10", [1009] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1009, "0")
        self.assertEqual(self.message(501, "state"), "closed")
        self.assertEqual(self.message(501, "position"), "30")
        self.mock.vars[501] = self.lua.eval('{[1004] = "10", [1005] = "10", [1001] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1004, "10")
        self.assertEqual(self.message(501, "position"), "0")
        self.assertEqual(self.message(501, "state"), "closed")

    def test_proxy_target_arriving_after_movement_ends(self):
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1009] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1009, "1")
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1009] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1009, "0")
        self.assertEqual(self.message(501, "state"), "closed")
        self.mock.vars[501] = self.lua.eval('{[1004] = "16", [1005] = "10", [1009] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1005, "10")
        self.assertEqual(self.message(501, "state"), "closed")
        self.assertEqual(self.message(501, "position"), "30")

    def test_inferred_endpoint_is_corrected_by_new_level(self):
        self.mock.vars[501] = self.lua.eval('{[1004] = "20", [1009] = "1"}')
        self.g.OnWatchedVariableChanged(501, 1009, "1")
        self.mock.vars[501] = self.lua.eval('{[1004] = "20", [1009] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1009, "0")
        self.assertEqual(self.message(501, "state"), "closed")
        self.assertEqual(self.message(501, "position"), "50")
        self.mock.vars[501] = self.lua.eval('{[1004] = "18", [1009] = "0"}')
        self.g.OnWatchedVariableChanged(501, 1004, "18")
        self.assertEqual(self.message(501, "state"), "open")
        self.assertEqual(self.message(501, "position"), "40")

    def test_invalid_or_opposite_proxy_target_uses_fallback(self):
        for target in ("99", "30"):
            with self.subTest(target=target):
                self.mock.vars[501] = self.lua.table_from({1004: "16", 1005: target, 1009: "1"})
                self.g.OnWatchedVariableChanged(501, 1009, "1")
                self.mock.vars[501] = self.lua.table_from({1004: "10", 1005: target, 1009: "0"})
                self.g.OnWatchedVariableChanged(501, 1009, "0")
                self.assertEqual(self.message(501, "state"), "closed")

    def test_confirmed_endpoints_override_conflicting_targets(self):
        for command, motion_var, endpoint_var, moving, endpoint in [
            ("OPEN", 1008, 1001, "opening", "closed"),
            ("CLOSE", 1009, 1003, "closing", "open"),
        ]:
            with self.subTest(command=command):
                self.command(501, "set", command)
                self.mock.vars[501] = self.lua.table_from({1004: "16", motion_var: "1"})
                self.g.OnWatchedVariableChanged(501, motion_var, "1")
                self.assertEqual(self.message(501, "state"), moving)
                self.mock.vars[501] = self.lua.table_from({
                    1004: "16", motion_var: "0", endpoint_var: "1"
                })
                self.g.OnWatchedVariableChanged(501, endpoint_var, "1")
                self.assertEqual(self.message(501, "state"), endpoint)
                self.assertEqual(self.message(501, "position"), "30")
                self.assertEqual(self.message(501, "state"), endpoint)

    def report(self, cover, variable, values):
        """The proxy's variables become `values`, and the bridge hears that `variable` changed."""
        self.mock.vars[cover] = self.lua.table_from(values)
        self.g.OnWatchedVariableChanged(cover, variable, values[variable])

    def test_known_target_is_corrected_by_new_level(self):
        """A blind stopped short of its target from a keypad: the level reported last is right."""
        for source in ("command", "proxy"):
            with self.subTest(source=source):
                self.g.ResetCoverSetup(501)
                target = {1005: "10"} if source == "proxy" else {}
                if source == "command":
                    self.command(501, "set", "CLOSE")
                self.report(501, 1009, {1004: "30", 1009: "1", **target})
                self.report(501, 1009, {1004: "30", 1009: "0", **target})
                self.assertEqual(self.message(501, "state"), "closed")
                self.report(501, 1004, {1004: "20", 1009: "0", **target})
                self.assertEqual(self.message(501, "state"), "open")
                self.assertEqual(self.message(501, "position"), "50")

    def test_command_without_movement_does_not_affect_a_later_one(self):
        """Closing a closed blind moves nothing. A keypad then opens it partway."""
        self.report(501, 1001, {1004: "10", 1001: "1"})
        self.command(501, "set", "CLOSE")
        self.report(501, 1008, {1004: "10", 1008: "1"})
        self.report(501, 1004, {1004: "20", 1008: "1"})
        self.report(501, 1008, {1004: "20", 1008: "0"})
        self.assertEqual(self.message(501, "state"), "open")

    def test_target_left_from_last_movement_is_ignored(self):
        """TARGET_LEVEL still says closed while the blind opens."""
        self.report(501, 1008, {1004: "10", 1005: "10", 1008: "1"})
        self.report(501, 1004, {1004: "20", 1005: "10", 1008: "1"})
        self.report(501, 1008, {1004: "20", 1005: "10", 1008: "0"})
        self.assertEqual(self.message(501, "state"), "open")

    def test_blind_at_its_target_is_not_moving(self):
        """The proxy leaves CLOSING or OPENING set when it was told to go where it already was."""
        for moving, level, state in [(1009, "10", "closed"), (1008, "30", "open")]:
            with self.subTest(state=state):
                self.g.ResetCoverSetup(501)
                self.report(501, moving, {1004: level, 1005: level, moving: "1"})
                self.assertEqual(self.message(501, "state"), state)

    def test_stop_with_unknown_position_ends_the_movement(self):
        """No level, no flags: the state must still not stay "opening" or "closing"."""
        for cover, unknown, stopped in [(501, {1004: "99"}, "None"), (501, {}, "open"), (502, {}, "open")]:
            for command, moving, state in [("OPEN", 1008, "opening"), ("CLOSE", 1009, "closing")]:
                with self.subTest(cover=cover, unknown=unknown, command=command):
                    self.g.ResetCoverSetup(cover)
                    self.command(cover, "set", command)
                    self.report(cover, moving, {**unknown, moving: "1"})
                    self.assertEqual(self.message(cover, "state"), state)
                    self.g.StopCover(cover)
                    self.report(cover, moving, {**unknown, moving: "0"})
                    self.assertEqual(self.message(cover, "state"), stopped)

    def test_excluded_cover(self):
        excluded_ids = "Excluded Device IDs (comma separated)"
        self.g.Properties[excluded_ids] = "501"
        self.g.ApplyDeviceExclusions()
        self.assertEqual(list(self.g.GetMonitoredList("COVER").values()), [502, 503])
        self.assertEqual(self.message(501, "config"), "")
        self.assertIsNone(self.mock.listeners["501:1004"])
        self.command(501, "set", "OPEN")
        self.assertEqual(len(self.mock.commands), 0)
        self.g.DiscoverAllDevices("COVER")
        self.assertEqual(list(self.g.GetMonitoredList("COVER").values()), [502, 503])

        self.g.Properties[excluded_ids] = ""
        self.g.ApplyDeviceExclusions()
        self.assertEqual(sorted(self.g.GetMonitoredList("COVER").values()), [501, 502, 503])
        self.command(501, "set", "OPEN")
        self.assertEqual(len(self.mock.commands), 1)

    def test_commands_and_range_conversion(self):
        for suffix, payload in [("set", "OPEN"), ("set", "CLOSE"), ("set", "STOP"),
                                ("position/set", "75"), ("position/set", "0"),
                                ("position/set", "100")]:
            self.command(501, suffix, payload)
        commands = list(self.mock.commands.values())
        self.assertEqual([c.command for c in commands], ["SET_LEVEL_TARGET", "SET_LEVEL_TARGET",
                                                        "STOP", "SET_LEVEL_TARGET",
                                                        "SET_LEVEL_TARGET", "SET_LEVEL_TARGET"])
        self.assertEqual([commands[i].params.LEVEL_TARGET for i in (0, 1, 3, 4, 5)],
                         [30, 10, 25, 10, 30])
        self.assertTrue(all(c.id == 501 for c in commands))

    def test_unsupported_and_invalid_commands(self):
        self.command(502, "set", "OPEN")
        self.command(502, "set", "CLOSE")
        count = len(self.mock.commands)
        for cover, suffix, payload in [
            (502, "set", "STOP"), (502, "position/set", "50"),
            (503, "position/set", "50"), (501, "position/set", "-1"),
            (501, "position/set", "101"), (501, "position/set", "invalid"),
            (501, "set", "INVALID"), (999, "set", "OPEN")
        ]:
            self.command(cover, suffix, payload)
        self.assertEqual(len(self.mock.commands), count)

    def test_stop_is_not_forwarded_when_capability_is_missing(self):
        self.command(503, "set", "STOP")
        self.assertEqual(len(self.mock.commands), 0)

    def test_cover_setup_only_requests_setup(self):
        self.assertTrue(all(r.command == "GET_SETUP" for r in self.mock.requests.values()))

    def test_malformed_setup_is_retried(self):
        self.mock.setup[501] = "<blind_setup>"
        self.g.ResetCoverSetup(501)
        self.assertEqual(self.g.GetCoverSetup(501).open, 1)
        self.mock.setup[501] = """<blind_setup><has_level>true</has_level>
            <levels minimum="0" maximum="100"><level name="Open" level="100"/>
            <level name="Closed" level="0"/></levels></blind_setup>"""
        self.assertEqual(self.g.GetCoverSetup(501).open, 100)

    def test_proxy_setup_levels(self):
        self.mock.setup[501] = """
            <blind_setup><has_level>True</has_level>
            <level_discrete_control>True</level_discrete_control><can_stop>True</can_stop>
            <levels minimum="0" maximum="100" resolution="1" unknown="-1" various="9999">
              <level name="Closed" id="2" level="0" level_setable="true"/>
              <level name="Open" id="1" level="100" level_setable="true"/>
              <level name="Stop" level_setable="false"/>
            </levels></blind_setup>
        """
        self.g.ResetCoverSetup(501)
        setup = self.g.GetCoverSetup(501)
        self.assertEqual((setup.closed, setup.open, setup.unknown), (0, 100, -1))
        self.assertTrue(setup.acceptsPosition)
        self.command(501, "set", "OPEN")
        self.command(501, "position/set", "75")
        commands = list(self.mock.commands.values())
        self.assertEqual([c.params.LEVEL_TARGET for c in commands], [100, 75])
        self.mock.vars[501] = self.lua.eval('{[1004] = "75"}')
        self.g.OnWatchedVariableChanged(501, 1004, "75")
        self.assertEqual(self.message(501, "position"), "75")

    def test_named_levels_take_precedence_over_bounds(self):
        self.mock.setup[501] = """
            <blind_setup><levels minimum="0" maximum="200" unknown="-1">
              <level name="Closed" level="0"/>
              <level name="Open" level="100"/>
              <level name="Secondary Closed" level="200"/>
            </levels></blind_setup>
        """
        self.g.ResetCoverSetup(501)
        setup = self.g.GetCoverSetup(501)
        self.assertEqual((setup.closed, setup.open), (0, 100))

    def test_unknown_position_allows_moving_either_way(self):
        """Home Assistant disables open at 100 and close at 0, and can't be sent "no position"."""
        for endpoint, level in [(1003, "30"), (1001, "10")]:
            with self.subTest(level=level):
                self.g.ResetCoverSetup(501)
                self.report(501, 1004, {1004: level, endpoint: "1"})
                self.assertIn(self.message(501, "position"), ("0", "100"))
                # The endpoint flags may be cleared later than the level, or not at all
                self.report(501, 1004, {1004: "99", 1000: "1", endpoint: "1"})
                self.assertEqual(self.message(501, "state"), "None")
                self.assertEqual(self.message(501, "position"), "50")

    def test_first_movement_from_unknown_position(self):
        self.report(501, 1004, {1004: "99"})
        self.command(501, "set", "OPEN")
        states = [self.message(501, "state")]
        for variable, values in [(1008, {1004: "99", 1008: "1"}), (1008, {1004: "99", 1008: "0"}),
                                 (1003, {1004: "99", 1003: "1"}), (1004, {1004: "30", 1003: "1"})]:
            self.report(501, variable, values)
            states.append(self.message(501, "state"))
        self.assertEqual(states, ["None", "opening", "open", "open", "open"])
        self.assertEqual(self.message(501, "position"), "100")

    def test_missing_level_is_not_published_as_position(self):
        self.mock.published["homeassistant/cover/control4_501/position"] = None
        self.report(501, 1008, {1008: "1"})
        self.assertIsNone(self.message(501, "position"))

    def add_groups(self):
        """Nested groups, connected as Control4's Blind Group driver reports it."""
        self.lua.execute("""
            local function addGroup(deviceID, proxyID, memberIDs)
                mock.names[proxyID] = "Group " .. proxyID
                mock.blinds[proxyID] = {}
                mock.vars[proxyID] = {[1004] = "0", [1006] = "Group"}
                mock.setup[proxyID] = mock.setup[503]
                mock.devices[deviceID] = {
                    driverFileName = "control4_blind_group.c4z", proxies = {[proxyID] = {}}
                }
                local consumers = {}
                for _, memberID in ipairs(memberIDs) do
                    table.insert(consumers, {deviceid = memberID, bindingid = 99})
                end
                mock.bindings[deviceID] = {deviceid = deviceID, bindings = {
                    {bindingid = 1, provider = true, bindingclasses = {{class = "BLIND_GROUP"}},
                        boundconsumers = consumers},
                    {bindingid = 5001, provider = true, bindingclasses = {{class = "BLIND"}},
                        boundconsumers = {{deviceid = proxyID, bindingid = 5001}}}
                }}
            end
            mock.devices, mock.bindings = {}, {}
            for proxyID in pairs(mock.blinds) do
                mock.vars[proxyID][1006] = "Shade"
                mock.devices[proxyID - 100] = {
                    driverFileName = "shade.c4z", proxies = {[proxyID] = {}}
                }
            end
            addGroup(600, 601, {503, 501})
            addGroup(610, 611, {601, 502})
            addGroup(620, 621, {})
            function C4:GetDevices() return mock.devices end
            function C4:GetBindingsByDevice(id) return mock.bindings[id] end
        """)
        self.g.DiscoverAllDevices("COVER")

    def test_group_lists_its_members(self):
        self.add_groups()
        config = self.config(601)
        self.assertEqual(config["group"], ["control4_cover_501", "control4_cover_503"])
        self.assertEqual(config["device"]["model"], "Blind Group")

    def test_group_in_a_group_is_not_expanded(self):
        self.add_groups()
        self.assertEqual(self.config(611)["group"], ["control4_cover_502", "control4_cover_601"])

    def test_group_without_connected_members_has_an_empty_list(self):
        self.add_groups()
        self.assertEqual(self.config(621)["group"], [])
        self.mock.bindings[610] = None
        self.g.DiscoverAllDevices("COVER")
        self.assertEqual(self.config(611)["group"], [])

    def test_group_survives_a_failing_binding_query(self):
        self.add_groups()
        self.lua.execute('function C4:GetBindingsByDevice() error("not available") end')
        self.g.DiscoverAllDevices("COVER")
        self.assertEqual(self.config(601)["group"], [])

    def test_single_blind_is_not_a_group(self):
        self.add_groups()
        self.assertNotIn("group", self.config(501))
        self.assertEqual(self.config(501)["device"]["model"], "Blind")

    def test_excluded_member_is_left_out_of_its_group(self):
        self.add_groups()
        exclusions = "Excluded Device IDs (comma separated)"
        self.g.Properties[exclusions] = "503"
        self.g.ApplyDeviceExclusions()
        self.g.PublishCoverDiscovery(601)
        self.assertEqual(self.config(601)["group"], ["control4_cover_501"])
        self.g.Properties[exclusions] = ""
        self.g.ApplyDeviceExclusions()
        self.g.PublishCoverDiscovery(601)
        self.assertEqual(self.config(601)["group"], ["control4_cover_501", "control4_cover_503"])

    def test_groups_can_be_excluded_by_driver(self):
        self.add_groups()
        self.g.Properties["Excluded Driver Files (comma separated)"] = "control4_blind_group.c4z"
        self.g.ApplyDeviceExclusions()
        self.assertEqual(sorted(self.g.GetMonitoredList("COVER").values()), [501, 502, 503])
        self.assertEqual(self.message(601, "config"), "")

    def test_config_names_the_driver(self):
        self.assertNotIn("model_id", self.config(501)["device"])  # The project doesn't list it
        self.add_groups()
        self.assertEqual(self.config(501)["device"]["model_id"], "shade.c4z")
        self.assertEqual(self.config(601)["device"]["model_id"], "control4_blind_group.c4z")

    def test_replaced_driver_is_read_again_by_discovery(self):
        self.add_groups()
        self.mock.devices[401].driverFileName = "new_shade.c4z"
        self.g.DiscoverAllDevices("COVER")
        self.assertEqual(self.config(501)["device"]["model_id"], "new_shade.c4z")

    def test_group_command_goes_to_the_group_only(self):
        self.add_groups()
        self.command(601, "set", "OPEN")
        self.assertEqual([entry.id for entry in self.mock.commands.values()], [601])

    def test_blind_whose_type_changes_to_group_is_published_again(self):
        self.assertNotIn("group", self.config(502))
        self.report(502, 1006, {1006: "Group"})
        self.assertEqual(self.config(502)["group"], [])

    def test_persistence_and_deleted_cover_cleanup(self):
        self.assertEqual(self.mock.persist["MonitoredCovers"], "501,502,503")
        self.mock.names[502] = None
        self.g.CleanupDeletedDevices()
        self.assertEqual(sorted(self.g.GetMonitoredList("COVER").values()), [501, 503])
        self.assertIsNone(self.mock.listeners["502:1000"])
        self.assertEqual(self.message(502, "config"), "")
        self.assertEqual(self.mock.persist["MonitoredCovers"], "501,503")
        self.command(502, "set", "OPEN")
        self.assertEqual(len(self.mock.commands), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

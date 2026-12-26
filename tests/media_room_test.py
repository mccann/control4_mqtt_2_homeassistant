"""Test source selection, type, turning on and volume for media rooms.

Run from the project directory with: python tests/media_room_test.py
Requires lupa, like the other Python tests.
"""
import json
import unittest
from pathlib import Path

from lupa import LuaRuntime

DRIVER = Path(__file__).resolve().parent.parent / "driver.lua"
ROOM_TOPIC = "homeassistant/media_player/control4_room_5"

SELECTED_DEVICE, AUDIO_DEVICE, VIDEO_DEVICE, POWER_STATE = 1000, 1001, 1002, 1010
APPLE_TV, BLU_RAY, RADIO, UNLISTED = 100, 101, 102, 103
ZONES, NOW_PLAYING, SCREENS_AND_LIFTS = 4294966298, 4294966299, 4294966307  # Not devices
DIGITAL_MEDIA = 100002

# Room 5 watches the Apple TV and Blu-ray, and listens to the Apple TV and radio
MOCK = r'''
Properties = {["Debug Mode"] = "Off"}
mock = {
    names = {[5] = "Den", [100] = "Apple TV", [101] = "Blu-ray", [102] = 'Radio "é"', [103] = "Navigator", [100002] = "Digital Media"},
    types = {[100002] = "DIGITAL_AUDIO_CLIENT"},
    vars = {[1010] = "0"},
    menus = {GET_WATCH_DEVICES = {100, 101}, GET_LISTEN_DEVICES = {100, 102}},
    persist = {}, published = {}, commands = {}, menuReads = 0,
    named = {[5] = {["1031"] = {name = "CURRENT MEDIA INFO", value = ""}}}, listeners = {}
}
C4 = setmetatable({}, {__index = function() return function() end end})
function C4:GetDeviceDisplayName(id) return mock.names[id] end
function C4:GetDeviceVariable(id, variable) return id == 5 and mock.vars[variable] or nil end
function C4:GetDeviceVariables(id) return mock.named[id] end
function C4:GetDevices() return {[90] = {proxies = {[100] = "Apple TV"}}} end
function C4:RegisterVariableListener(id, variable) mock.listeners[id .. ":" .. variable] = true end
function C4:UnregisterVariableListener(id, variable) mock.listeners[id .. ":" .. variable] = nil end
function C4:PersistGetValue(key) return mock.persist[key] end
function C4:PersistSetValue(key, value) mock.persist[key] = value end
function C4:SendToDevice(id, command, params)
    local menu = mock.menus[command]
    if not menu then
        table.insert(mock.commands, {id = id, command = command, deviceid = params.deviceid, level = params.LEVEL})
        return
    end
    mock.menuReads = mock.menuReads + 1
    local xml = "<sources>"
    for _, source in ipairs(menu) do
        xml = xml .. "<source><id>" .. source .. "</id><type>" .. (mock.types[source] or "HDMI") .. "</type></source>"
    end
    return xml .. "</sources>"
end
'''


class MediaRoomTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(MOCK)
        self.lua.execute(DRIVER.read_text(encoding="utf-8") + """
            function testMonitorRoom() gMonitoredMediaRooms = {5}; gMQTTConnected = true end
            testRoomEvents = ROOM_EVENTS""")
        self.lua.execute("""
            function PublishMQTT(topic, payload) mock.published[topic] = payload; return true end
            function PublishMediaRoomStateDebounced(roomID) PublishMediaRoomState(roomID) end
            testMonitorRoom()
        """)
        self.g = self.lua.globals()
        self.mock = self.g.mock

    def set_menus(self, watch, listen):
        self.mock.menus.GET_WATCH_DEVICES = self.lua.table_from(watch)
        self.mock.menus.GET_LISTEN_DEVICES = self.lua.table_from(listen)

    def change(self, variable, value):
        self.mock.vars[variable] = str(value)
        self.g.OnWatchedVariableChanged(5, variable, str(value))

    def room_event(self, name):
        self.g.OnDeviceEvent(5, self.g.testRoomEvents[name])

    def set_tracking(self, setting):
        name = self.g.BUTTON_PRESS_TRACKING_PROPERTY
        self.g.Properties[name] = setting
        self.g.OnPropertyChanged(name)

    def set_playback(self, device, **variables):
        """Give a device playback variables, numbered from 1001 as a driver's own are."""
        self.lua.globals().mock.named[device] = self.lua.table_from({
            str(1001 + i): self.lua.table_from({"name": name, "value": value})
            for i, (name, value) in enumerate(variables.items())})

    def set_media_info(self, xml):
        self.mock.named[5]["1031"].value = xml
        self.g.OnWatchedVariableChanged(5, 1031, xml)

    def send(self, payload):
        if isinstance(payload, dict):
            payload = json.dumps(payload)
        self.g.HandleMQTTCommand(ROOM_TOPIC + "/set", payload)

    def state(self):
        return json.loads(self.mock.published[ROOM_TOPIC + "/state"])

    def commands(self):
        return [(c.id, c.command, c.deviceid) for c in self.mock.commands.values()]

    def test_state_lists_the_sources_of_both_menus_once(self):
        self.g.PublishMediaRoomState(5)
        self.assertIsNone(self.state()["source"])
        self.assertEqual(self.state()["sources"], [
            {"id": APPLE_TV, "name": "Apple TV"},
            {"id": BLU_RAY, "name": "Blu-ray"},
            {"id": RADIO, "name": 'Radio "é"'}])

    def test_source_changes_are_published(self):
        self.change(POWER_STATE, 1)
        self.change(SELECTED_DEVICE, BLU_RAY)
        self.assertEqual(self.state()["source"], "Blu-ray")
        self.change(SELECTED_DEVICE, 0)
        self.assertIsNone(self.state()["source"])
        self.change(AUDIO_DEVICE, RADIO)
        self.assertEqual(self.state()["source"], 'Radio "é"')

    def test_listed_source_counts_over_an_unlisted_selected_device(self):
        self.change(SELECTED_DEVICE, UNLISTED)
        self.assertEqual(self.state()["source"], "Navigator")
        self.change(VIDEO_DEVICE, APPLE_TV)
        self.assertEqual(self.state()["source"], "Apple TV")

    def test_sources_sharing_a_name_are_told_apart(self):
        self.mock.names[BLU_RAY] = "Apple TV"
        self.g.PublishMediaRoomState(5)
        self.assertEqual([s["name"] for s in self.state()["sources"]],
                         ["Apple TV (100)", "Apple TV (101)", 'Radio "é"'])

    def test_select_source(self):
        for source in (APPLE_TV, RADIO):
            self.send({"command": "select_source", "source_id": source})
        self.assertEqual(self.commands(), [
            (5, "SELECT_VIDEO_DEVICE", APPLE_TV), (5, "SELECT_AUDIO_DEVICE", RADIO)])

    def test_unknown_source_is_not_selected(self):
        self.send({"command": "select_source", "source_id": 999})
        self.send({"command": "select_source"})
        self.assertEqual(self.commands(), [])

    def test_turn_on_selects_the_last_source(self):
        self.change(POWER_STATE, 1)
        self.change(SELECTED_DEVICE, RADIO)
        self.change(POWER_STATE, 0)
        self.change(SELECTED_DEVICE, 0)
        self.send("ON")
        self.assertEqual(self.commands(), [(5, "SELECT_AUDIO_DEVICE", RADIO)])

    def test_turn_on_takes_the_first_source_without_a_usable_last_one(self):
        self.send("ON")
        self.mock.persist["MediaRoomLastSource_5"] = str(UNLISTED)
        self.send("ON")
        self.assertEqual(self.commands(), [(5, "SELECT_VIDEO_DEVICE", APPLE_TV)] * 2)

    def test_turn_on_leaves_a_room_that_is_on_alone(self):
        self.change(POWER_STATE, 1)
        self.send("ON")
        self.assertEqual(self.commands(), [])

    def test_room_without_sources(self):
        self.set_menus([], [])
        self.send("ON")
        self.assertEqual(self.commands(), [])
        self.g.PublishMediaRoomState(5)
        self.assertEqual(self.state()["sources"], [])
        self.set_menus([BLU_RAY], [])  # Not ready before: asked again
        self.g.PublishMediaRoomState(5)
        self.assertEqual(self.state()["sources"], [{"id": BLU_RAY, "name": "Blu-ray"}])

    def test_entries_that_navigators_do_not_show_are_left_out(self):
        self.set_menus([SCREENS_AND_LIFTS], [ZONES, NOW_PLAYING, DIGITAL_MEDIA, RADIO])
        self.g.PublishMediaRoomState(5)
        self.assertEqual(self.state()["sources"], [{"id": RADIO, "name": 'Radio "é"'}])
        self.send("ON")
        self.assertEqual(self.commands(), [(5, "SELECT_AUDIO_DEVICE", RADIO)])

    def test_menus_are_read_again_only_when_needed(self):
        self.g.PublishMediaRoomState(5)
        reads = self.mock.menuReads
        self.set_menus([BLU_RAY], [])
        self.g.PublishMediaRoomState(5)
        self.assertEqual(self.mock.menuReads, reads)
        self.send({"command": "request_state"})
        self.assertEqual(self.state()["sources"], [{"id": BLU_RAY, "name": "Blu-ray"}])

    def test_type_follows_the_menus(self):
        for watch, listen, expected in (
                ([APPLE_TV], [RADIO], "tv"), ([APPLE_TV], [], "tv"), ([], [RADIO], "speaker"), ([], [], None)):
            self.set_menus(watch, listen)
            self.g.RefreshMediaRoomState(5)
            self.assertEqual(self.state()["device_class"], expected)

    def test_button_presses_are_tracked_by_default(self):
        self.change(POWER_STATE, 1)
        self.assertEqual(self.state()["state"], "idle")
        for event, expected in (("PLAY", "playing"), ("PLAY", "paused"), ("PAUSE", "playing"), ("PAUSE", "paused"),
                                ("SCAN_FWD", "playing"), ("STOP_SCAN_FWD", "paused"), ("STOP", "idle")):
            self.room_event(event)
            self.assertEqual(self.state()["state"], expected)

    def test_source_is_not_read_while_button_presses_are_tracked(self):
        self.set_playback(BLU_RAY, PLAYING="1")
        self.set_media_info(f"<mediainfo><deviceid>{BLU_RAY}</deviceid></mediainfo>")
        self.change(POWER_STATE, 1)
        self.assertEqual(self.state()["state"], "idle")
        self.assertEqual(set(self.mock.listeners), set())

    def test_changing_the_tracking_setting_takes_effect_at_once(self):
        self.set_playback(BLU_RAY, PAUSED="1")
        self.set_media_info(f"<mediainfo><deviceid>{BLU_RAY}</deviceid></mediainfo>")
        self.change(POWER_STATE, 1)
        self.room_event("PLAY")
        self.set_tracking("Disabled")
        self.assertEqual(self.state()["state"], "paused")
        self.assertEqual(set(self.mock.listeners), {"5:1031", f"{BLU_RAY}:1001"})
        self.set_tracking("Enabled")
        self.assertEqual(self.state()["state"], "idle")
        self.assertEqual(set(self.mock.listeners), set())

    def test_the_setting_is_in_the_driver_and_on_by_default(self):
        xml = (DRIVER.parent / "driver.xml").read_text(encoding="utf-8")
        setting = xml.split(f"<name>{self.g.BUTTON_PRESS_TRACKING_PROPERTY}</name>")[1].split("</property>")[0]
        self.assertIn("<default>Enabled</default>", setting)

    def test_transport_events_do_not_change_the_state(self):
        self.set_tracking("Disabled")
        self.change(SELECTED_DEVICE, APPLE_TV)
        self.change(POWER_STATE, 1)
        for event in ("PLAY", "PAUSE", "PLAY", "SCAN_FWD", "STOP_SCAN_FWD", "STOP"):
            self.room_event(event)
            self.g.PublishMediaRoomState(5)
            self.assertEqual(self.state()["state"], "on")

    def test_new_source_makes_the_playback_state_unknown(self):
        self.set_tracking("Disabled")
        self.change(POWER_STATE, 1)
        self.change(SELECTED_DEVICE, APPLE_TV)
        self.send({"command": "sync_state", "state": "playing"})
        self.change(VIDEO_DEVICE, APPLE_TV)  # Still the same source
        self.assertEqual(self.state()["state"], "playing")
        self.change(SELECTED_DEVICE, BLU_RAY)
        self.assertEqual(self.state()["state"], "on")

    def test_turning_off_makes_the_playback_state_unknown(self):
        self.set_tracking("Disabled")
        self.change(POWER_STATE, 1)
        self.send({"command": "sync_state", "state": "playing"})
        self.change(POWER_STATE, 0)
        self.assertEqual(self.state()["state"], "off")
        self.change(POWER_STATE, 1)
        self.assertEqual(self.state()["state"], "on")

    def test_playback_state_comes_from_the_playing_device(self):
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        self.change(POWER_STATE, 1)
        self.set_playback(BLU_RAY, PLAYING="0", PAUSED="0", STOPPED="0")
        self.set_media_info(f"<mediainfo><deviceid>{RADIO}</deviceid><medSrcDev>{BLU_RAY}</medSrcDev></mediainfo>")
        self.send({"command": "sync_state", "state": "paused"})  # Doesn't count for a source that reports its state
        self.assertEqual(self.state()["state"], "on")
        for variable, name, expected in ((1001, "PLAYING", "playing"), (1002, "PAUSED", "paused"),
                                         (1003, "STOPPED", "on")):
            for value in ("1", "True"):
                self.set_playback(BLU_RAY, **{"PLAYING": "0", "PAUSED": "0", "STOPPED": "0", name: value})
                self.g.OnWatchedVariableChanged(BLU_RAY, variable, value)
                self.assertEqual(self.state()["state"], expected)

    def test_playback_state_comes_from_the_protocol_device_behind_a_proxy(self):
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        self.change(POWER_STATE, 1)
        self.set_playback(90, PLAYING="1")
        self.set_media_info(f"<mediainfo><deviceid>{APPLE_TV}</deviceid></mediainfo>")
        self.assertEqual(self.state()["state"], "playing")

    def test_sync_state_counts_for_a_source_without_playback_variables(self):
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        self.change(POWER_STATE, 1)
        self.set_media_info(f"<mediainfo><deviceid>{RADIO}</deviceid></mediainfo>")
        self.assertEqual(self.state()["state"], "on")
        for synced, expected in (("playing", "playing"), ("paused", "paused"), ("idle", "idle"), ("off", "on")):
            self.send({"command": "sync_state", "state": synced})
            self.assertEqual(self.state()["state"], expected)

    def test_only_the_playing_device_is_watched(self):
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        self.set_playback(BLU_RAY, PLAYING="1")
        self.set_playback(RADIO, PLAYING="1")
        self.set_media_info(f"<mediainfo><deviceid>{BLU_RAY}</deviceid></mediainfo>")
        self.assertEqual(set(self.mock.listeners), {"5:1031", f"{BLU_RAY}:1001"})
        self.g.WatchPlaybackVariables(6, self.g.ReadSourcePlayback(5).variables)  # Another room shares it
        self.set_media_info(f"<mediainfo><deviceid>{RADIO}</deviceid></mediainfo>")
        self.assertIn(f"{BLU_RAY}:1001", set(self.mock.listeners))
        self.g.WatchPlaybackVariables(6, self.lua.table())
        self.assertEqual(set(self.mock.listeners), {"5:1031", f"{RADIO}:1001"})
        self.set_media_info("")
        self.assertEqual(set(self.mock.listeners), {"5:1031"})

    def test_media_info_formats(self):
        for text, expected in (("<mediainfo><medSrcDev>7</medSrcDev></mediainfo>", 7),
                               ('{"mediainfo": {"deviceid": 8}}', 8), ('{"medSrcDev":"9","deviceid":"8"}', 9),
                               ("<mediainfo><deviceid>0</deviceid></mediainfo>", None),
                               ("<mediainfo><deviceid></deviceid><title>5</title></mediainfo>", None), ("", None)):
            self.assertEqual(self.g.GetPlayingDeviceID(text), expected)

    def test_volume_is_set_to_the_nearest_level(self):
        for level in range(101):
            self.send(str(level / 100))
        self.assertEqual([c.level for c in self.mock.commands.values()], list(range(101)))

    def test_volume_steps(self):
        self.send({"command": "volume_up"})
        self.send({"command": "volume_down"})
        self.assertEqual([c.command for c in self.mock.commands.values()], ["PULSE_VOL_UP", "PULSE_VOL_DOWN"])

    def test_room_listens_for_source_changes(self):
        self.lua.execute("""
            mock.listeners = {}
            function C4:RegisterVariableListener(id, variable) mock.listeners[variable] = id end
            SubscribeToMediaRoom(5)
        """)
        for variable in (SELECTED_DEVICE, AUDIO_DEVICE, VIDEO_DEVICE):
            self.assertEqual(self.mock.listeners[variable], 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)

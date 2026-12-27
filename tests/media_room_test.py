"""Test source selection, type, turning on and volume for media rooms.

Run from the project directory with: python tests/media_room_test.py
Requires lupa, like the other Python tests.
"""
import base64
import json
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from xml.sax.saxutils import escape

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
        self.lua.globals().C4["ParseXml"] = lambda _, xml: self.parse_xml(xml)
        self.lua.globals().C4["Base64Decode"] = lambda _, text: base64.b64decode(text).decode()
        self.lua.globals().C4["JsonDecode"] = lambda _, text: self.to_lua(json.loads(text))
        self.lua.globals().C4["GetControllerNetworkAddress"] = lambda _: "192.0.2.1"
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

    def to_lua(self, value):
        if isinstance(value, dict):
            return self.lua.table_from({key: self.to_lua(item) for key, item in value.items()})
        if isinstance(value, list):
            return self.lua.table_from([self.to_lua(item) for item in value])
        return value

    def parse_xml(self, xml):
        def to_table(element):
            return self.lua.table_from({
                "Name": element.tag, "Value": element.text or "",
                "ChildNodes": self.lua.table_from([to_table(child) for child in element])})
        return to_table(ElementTree.fromstring(xml))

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

    def test_source_mode_tells_watching_from_listening(self):
        self.change(POWER_STATE, 1)
        self.assertIsNone(self.state()["source_mode"])
        for selected, video, audio, expected in (
                (APPLE_TV, APPLE_TV, APPLE_TV, "watch"),
                (APPLE_TV, 0, APPLE_TV, "listen"),       # The same source, such as for AirPlay
                (APPLE_TV, APPLE_TV, 0, "watch"),
                (RADIO, APPLE_TV, RADIO, "listen"),      # With the video of another source
                (APPLE_TV, APPLE_TV, RADIO, "watch"),
                (APPLE_TV, BLU_RAY, BLU_RAY, "watch"),   # The source plays through another device
                (0, 0, RADIO, "listen"),
                (APPLE_TV, 0, 0, None),
                (0, 0, 0, None)):
            self.change(SELECTED_DEVICE, selected)
            self.change(AUDIO_DEVICE, audio)
            self.change(VIDEO_DEVICE, video)
            with self.subTest(selected=selected, video=video, audio=audio):
                self.assertEqual(self.state()["source_mode"], expected)

    def test_streaming_service_is_listened_to(self):
        self.play_digital_media(RADIO)
        self.change(AUDIO_DEVICE, DIGITAL_MEDIA)
        for video in (0, APPLE_TV):
            self.change(VIDEO_DEVICE, video)
            self.assertEqual(self.state()["source"], 'Radio "é"')
            self.assertEqual(self.state()["source_mode"], "listen")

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
        self.assertEqual(set(self.mock.listeners), {"5:1031"})  # The media info, not the source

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
        self.assertEqual(set(self.mock.listeners), {"5:1031"})  # The media info, not the source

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

    def test_playback_state_in_words(self):
        """Spotify Connect has a State variable on its protocol device, which stays "paused" after it stops."""
        def set_state(word):
            self.set_playback(90, State=word)
            self.g.OnWatchedVariableChanged(90, 1001, word)
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        set_state("playing")
        self.play_digital_media(APPLE_TV)  # The proxy of device 90
        for word, expected in (("playing", "playing"), ("paused", "paused"), ("Playing", "playing"),
                               ("stopped", "on"), ("something else", "on"), ("", "on"), ("paused", "paused")):
            set_state(word)
            self.assertEqual(self.state()["state"], expected)
        self.change(POWER_STATE, 0)
        self.assertEqual(self.state()["state"], "off")
        self.change(POWER_STATE, 1)
        self.set_media_info("")
        self.assertEqual(self.state()["state"], "on")

    def set_queues(self, *queues):
        """Give Digital Media a queue for each (state, rooms)."""
        xml = "".join(f"<queue><id>1</id><state>{state}</state><song id='' source='2'/><rooms>"
                      + "".join(f"<id>{room}</id>" for room in rooms) + "</rooms></queue>" for state, rooms in queues)
        self.set_playback(DIGITAL_MEDIA, QUEUE_STATUS_V2=f"<queues>{xml}</queues>")
        self.g.OnWatchedVariableChanged(DIGITAL_MEDIA, 1001, "")

    def test_playback_state_comes_from_the_queue_of_digital_media(self):
        """TuneIn doesn't report its own state."""
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        self.set_queues(("Play", [5]))
        self.play_digital_media(RADIO)
        for queues, expected in (([("Play", [5])], "playing"), ([("Pause", [5])], "paused"), ([("Stop", [5])], "on"),
                                 ([("Play", [55, 15]), ("Pause", [9, 5])], "paused"),
                                 ([("Play", [9])], "on"), ([], "on"), ([("Play", [5])], "playing")):
            self.set_queues(*queues)
            self.assertEqual(self.state()["state"], expected)
        self.change(POWER_STATE, 0)
        self.assertEqual(self.state()["state"], "off")

    def test_source_state_counts_over_the_queue(self):
        """Spotify's queue says "Play" while it is paused."""
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        self.set_playback(90, State="paused")
        self.set_queues(("Play", [5]))
        self.play_digital_media(APPLE_TV)
        self.assertEqual(self.state()["state"], "paused")

    def test_app_name(self):
        for tracking in ("Enabled", "Disabled"):
            self.set_tracking(tracking)
            self.g.PublishMediaRoomState(5)
            self.change(POWER_STATE, 1)
            self.change(SELECTED_DEVICE, APPLE_TV)
            for variable in ("APP_NAME", "CURRENT_SERVICE"):
                self.set_playback(90, **{variable: "Spotify"})
                self.set_media_info(f"<mediainfo><deviceid>{APPLE_TV}</deviceid></mediainfo>")
                self.assertEqual(self.state()["app_name"], "Spotify")
                self.set_playback(90, **{variable: "TuneIn"})
                self.g.OnWatchedVariableChanged(90, 1001, "TuneIn")
                self.assertEqual(self.state()["app_name"], "TuneIn")
            self.set_playback(90, APP_NAME="")
            self.g.PublishMediaRoomState(5)
            self.assertIsNone(self.state()["app_name"])
            self.set_playback(90, APP_NAME="Spotify")
            self.change(SELECTED_DEVICE, BLU_RAY)  # The media info is still the Apple TV's
            self.assertIsNone(self.state()["app_name"])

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

    def play_digital_media(self, service, details=""):
        self.change(POWER_STATE, 1)
        self.change(SELECTED_DEVICE, DIGITAL_MEDIA)
        self.set_media_info(f"<mediainfo><deviceid>{DIGITAL_MEDIA}</deviceid>"
                            f"<medSrcDev>{service}</medSrcDev>{details}</mediainfo>")

    def now_playing(self):
        return {name: value for name, value in self.state().items() if name.startswith("media_") and value}

    def test_digital_media_shows_the_service_it_plays(self):
        for tracking in ("Enabled", "Disabled"):
            self.set_tracking(tracking)
            self.g.PublishMediaRoomState(5)
            self.play_digital_media(RADIO)
            self.assertEqual(self.state()["source"], 'Radio "é"')
            self.play_digital_media(UNLISTED)
            self.assertEqual(self.state()["source"], "Navigator")
            self.set_media_info("")
            self.assertEqual(self.state()["source"], "Digital Media")

    def test_digital_media_service_is_used_to_turn_on_again(self):
        self.g.PublishMediaRoomState(5)
        self.play_digital_media(RADIO)
        self.change(SELECTED_DEVICE, 0)
        self.change(POWER_STATE, 0)
        self.send("ON")
        self.assertEqual(self.commands(), [(5, "SELECT_AUDIO_DEVICE", RADIO)])

    def test_synced_state_is_forgotten_when_the_service_changes(self):
        self.set_tracking("Disabled")
        self.g.PublishMediaRoomState(5)
        self.play_digital_media(RADIO)
        self.send({"command": "sync_state", "state": "paused"})
        self.play_digital_media(RADIO, "<title>Next song</title>")
        self.assertEqual(self.state()["state"], "paused")
        self.play_digital_media(APPLE_TV)
        self.assertEqual(self.state()["state"], "on")

    def test_now_playing_details(self):
        self.g.PublishMediaRoomState(5)
        for url, expected in (("https://example.com/a.jpg?b=1&c=2", "https://example.com/a.jpg?b=1&c=2"),
                              ("controller://art/a.jpg", "http://192.0.2.1/art/a.jpg"), ("file:///a.jpg", None)):
            image = base64.b64encode(url.encode()).decode()
            self.play_digital_media(RADIO, f"<title>Say &quot;é&quot;</title><artist>A &amp; B</artist>"
                                           f"<album>LP</album><channel>FM 1</channel><img>{image}</img>")
            details = {"media_title": 'Say "é"', "media_artist": "A & B", "media_album": "LP", "media_channel": "FM 1"}
            if expected:
                details["media_image_url"] = expected
            self.assertEqual(self.now_playing(), details)
        self.play_digital_media(RADIO, "<title/><artist></artist>")
        self.assertEqual(self.now_playing(), {})
        self.set_media_info("not xml")
        self.assertEqual(self.now_playing(), {})

    def play_spotify(self, *tracks):
        """Play tracks given as Spotify Connect does: escaped JSON inside the stream status."""
        tracks_json = json.dumps({"tracks": tracks}).replace("\\", "\\\\").replace('"', '\\"')
        self.play_digital_media(RADIO, "<streamStatus>audioquality=Radio,status=OK_playing,"
                                       f'title="{escape(tracks_json)}"</streamStatus>')

    def test_context_is_what_the_current_track_is_played_from(self):
        self.g.PublishMediaRoomState(5)
        other = {"playback_source": "Other", "playback_source_uri": "spotify:playlist:1"}
        for name, uri, expected_type in (('Rock & "Roll", {é}', "spotify:playlist:2", "playlist"),
                                         ("Old", "spotify:user:me:playlist:2", "playlist"),
                                         ("LP", "spotify:album:3", "album"), ("Band", "spotify:artist:4", "artist"),
                                         ("Podcast", "spotify:show:5", "show"),
                                         ("Radio", "spotify:station:artist:4", "station"),
                                         ("Liked Songs", "spotify:collection", "collection"),
                                         ("Liked Songs", "spotify:user:me:collection", "collection"),
                                         ("Mix", "", None)):
            current = {"playback_source": name, "playback_source_uri": uri, "current": True}
            self.play_spotify(other, current, other)
            self.assertEqual(self.state()["media_context"], name)
            self.assertEqual(self.state()["media_context_type"], expected_type)

    def test_no_context_without_a_current_track(self):
        self.g.PublishMediaRoomState(5)
        for tracks in ((), ({"playback_source": "Other"},), ({"current": True},)):
            self.play_spotify(*tracks)
            self.assertIsNone(self.state()["media_context"])
        for status in ("status=OK_playing", 'title="{broken}"', 'title="Song"'):
            self.play_digital_media(RADIO, f"<title>Song</title><streamStatus>{status}</streamStatus>")
            self.assertIsNone(self.state()["media_context"])
            self.assertEqual(self.state()["media_title"], "Song")

    def test_details_left_from_another_source_are_not_shown(self):
        self.g.PublishMediaRoomState(5)
        self.play_digital_media(RADIO, "<title>Song</title>")
        self.assertEqual(self.now_playing(), {"media_title": "Song"})
        self.change(SELECTED_DEVICE, BLU_RAY)
        self.assertEqual(self.now_playing(), {})
        self.assertEqual(self.state()["source"], "Blu-ray")
        self.change(SELECTED_DEVICE, DIGITAL_MEDIA)
        self.change(POWER_STATE, 0)
        self.assertEqual(self.now_playing(), {})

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

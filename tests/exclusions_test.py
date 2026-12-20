"""Test device and proxy exclusions. Run with python tests/exclusions_test.py."""
import unittest
from pathlib import Path

from lupa import LuaRuntime

DRIVER = Path(__file__).resolve().parent.parent / "driver.lua"


# Lights 10 and 20 are stored by protocol device ID, outlets 501-503 by proxy ID
MOCK = r'''
Properties = {["Debug Mode"] = "Off"}
mock = {
    names = {[501] = "Outlet A", [502] = "Outlet B", [503] = "Outlet C",
        [10] = "Light A", [11] = "Light A", [20] = "Light B", [21] = "Light B"},
    listeners = {}, commands = {}, published = {}, persist = {}
}
C4 = setmetatable({}, {__index = function() return function() end end})
function C4:GetDevicesByC4iName(name)
    if name == "light_v2.c4i" then return {[501] = {}, [502] = {}, [503] = {}} end
    if name == "outlet_switch_loz5s1_lua.c4z" then return {[500] = {}, [503] = {}} end
    return {}
end
function C4:GetDevices()
    return {
        [500] = {proxies = {[501] = {}, [502] = {}}},
        [503] = {},
        [10] = {proxies = {[11] = {}, [12] = {}}},
        [20] = {proxies = {[21] = {}}}
    }
end
function C4:GetProxyDevicesById(id)
    if id == 10 then return "11,12" end
    if id == 20 then return "21" end
    if id == 500 then return "501,502" end
    return nil
end
function C4:GetDeviceDisplayName(id) return mock.names[id] end
function C4:GetDeviceVariable(id, var) return "1" end
function C4:RegisterVariableListener(id, var) mock.listeners[id .. ":" .. var] = true end
function C4:UnregisterVariableListener(id, var) mock.listeners[id .. ":" .. var] = nil end
function C4:SendToDevice(id, command, params)
    table.insert(mock.commands, {id = id, command = command, params = params or {}})
end
function C4:PersistSetValue(key, value) mock.persist[key] = value end
function C4:PersistGetValue(key) return mock.persist[key] end
'''


class ExclusionTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(MOCK)
        self.lua.execute(DRIVER.read_text(encoding="utf-8") +
                         "\nfunction testConnect() gMQTTConnected = true end")
        self.lua.execute("""
            testRealPublish = PublishMQTT
            function PublishMQTT(topic, payload, qos, retain)
                mock.published[topic] = {payload = payload}
                return true
            end
            testConnect()
            assert(DiscoverAllDevices("OUTLET"))
            mock.persist.MonitoredLights = "10,20"
            LoadMonitoredDevices("LIGHT")
        """)
        self.g = self.lua.globals()
        self.mock = self.g.mock

    def exclude(self, ids):
        self.g.Properties["Excluded Device IDs (comma separated)"] = ids
        self.g.ApplyDeviceExclusions()

    def ids(self, kind):
        return sorted(self.g.GetMonitoredList(kind).values())

    def test_parent_and_proxy_exclusions(self):
        self.exclude(" 500, 11, invalid, 11 ")
        self.assertEqual(self.ids("OUTLET"), [503])
        self.assertEqual(self.ids("LIGHT"), [20])
        self.assertFalse(self.g.IsDeviceMonitored(10, "LIGHT"))
        self.assertEqual(self.mock.published["homeassistant/switch/control4_501/config"].payload, "")
        self.assertEqual(self.mock.published["homeassistant/switch/control4_502/config"].payload, "")
        self.assertEqual(self.mock.persist.MonitoredLights, "20,10")
        count = len(self.mock.commands)
        self.g.HandleMQTTCommand("homeassistant/switch/control4_501/set", "ON")
        self.assertEqual(len(self.mock.commands), count)
        self.g.DiscoverAllDevices("OUTLET")
        self.assertEqual(self.ids("OUTLET"), [503])

    def test_restore_previous_devices(self):
        self.exclude("501, 11")
        self.assertEqual(self.ids("OUTLET"), [502, 503])
        self.assertEqual(self.ids("LIGHT"), [20])
        self.exclude("")
        self.assertEqual(self.ids("OUTLET"), [501, 502, 503])
        self.assertEqual(self.ids("LIGHT"), [10, 20])
        self.g.HandleMQTTCommand("homeassistant/switch/control4_501/set", "ON")
        self.assertEqual(self.mock.commands[len(self.mock.commands)].id, 501)

    def test_excluded_direct_add_is_rejected(self):
        self.exclude("10")
        self.assertFalse(self.g.AddLightToMonitor(10))
        self.assertFalse(self.g.AddSwitchToMonitor(10))

    def test_invalid_entries_are_ignored(self):
        self.exclude(" , abc, -1, 0, 501x ")
        self.assertEqual(self.ids("OUTLET"), [501, 502, 503])
        self.assertEqual(self.ids("LIGHT"), [10, 20])

    def test_late_publishes_are_blocked(self):
        self.exclude("501, 11")
        self.assertFalse(self.g.testRealPublish("homeassistant/switch/control4_501/state", "ON", 0, True))
        self.assertFalse(self.g.testRealPublish("homeassistant/light/control4_10/config", "{}", 1, True))
        self.assertFalse(self.g.testRealPublish("homeassistant/light/control4_11/state", "ON", 0, True))

    def test_contact_bindings_survive_exclusion(self):
        self.g.Properties["Contact Sensor Binding Map"] = "501:300:Bedroom Door"
        self.g.LoadContactSensorBindingMap()
        self.exclude("501")
        self.assertEqual(self.ids("CONTACT_SENSOR"), [])
        self.assertEqual(self.g.Properties["Contact Sensor Binding Map"], "501:300:Bedroom Door")
        self.exclude("")
        self.assertEqual(self.ids("CONTACT_SENSOR"), [501])

    def test_exclude_protocol_driver_by_filename(self):
        self.lua.execute("""
            function C4:GetDevices()
                return {
                    [10] = {driverFileName = "control4_philips_hue_light.c4z",
                        proxies = {[11] = {driverFileName = "light_v2.c4i"}}},
                    [20] = {driverFileName = "other_dimmer.c4z",
                        proxies = {[21] = {driverFileName = "light_v2.c4i"}}},
                    [500] = {driverFileName = "outlet_driver.c4z", proxies = {[501] = {}, [502] = {}}},
                    [503] = {driverFileName = "other_outlet.c4z"}
                }
            end
        """)
        self.g.Properties["Excluded Driver Files (comma separated)"] = " Control4_Philips_Hue_Light.C4Z "
        self.g.ApplyDeviceExclusions()
        self.assertEqual(self.ids("LIGHT"), [20])
        self.assertEqual(self.ids("OUTLET"), [501, 502, 503])
        self.assertFalse(self.g.IsDeviceMonitored(10, "LIGHT"))
        self.g.Properties["Excluded Driver Files (comma separated)"] = ""
        self.g.ApplyDeviceExclusions()
        self.assertEqual(self.ids("LIGHT"), [10, 20])

    def test_driver_exclusion_with_protocol_subtable(self):
        self.lua.execute("""
            function C4:GetDevices()
                return {
                    [11] = {driverFileName = "light_v2.c4i",
                        protocol = {[10] = {driverFileName = "hue.c4z"}}},
                    [21] = {driverFileName = "light_v2.c4i",
                        protocol = {[20] = {driverFileName = "other.c4z"}}}
                }
            end
        """)
        self.g.Properties["Excluded Driver Files (comma separated)"] = "hue.c4z"
        self.g.ApplyDeviceExclusions()
        self.assertTrue(self.g.IsDeviceExcluded(11))
        self.assertFalse(self.g.IsDeviceExcluded(21))

    def test_driver_lookup_failure_blocks_sync_until_retried(self):
        self.lua.execute("function C4:GetDevices() return nil end")
        self.g.Properties["Excluded Driver Files (comma separated)"] = "hue.c4z"
        self.g.ApplyDeviceExclusions()
        self.assertFalse(self.g.IsDeviceMonitored(501, "OUTLET"))
        self.assertFalse(self.g.testRealPublish("homeassistant/switch/control4_501/state", "ON", 0, True))
        self.lua.execute("""
            function C4:GetDevices()
                return {[500] = {driverFileName = "hue.c4z", proxies = {[501] = {}}}}
            end
        """)
        self.g.ApplyDeviceExclusions()
        self.assertFalse(self.g.IsDeviceMonitored(501, "OUTLET"))
        self.assertTrue(self.g.IsDeviceMonitored(502, "OUTLET"))

    def test_media_room_excluded_when_entered_is_added_later(self):
        self.mock.names[5] = "Living Room"
        self.g.Properties["Media Room IDs (comma separated)"] = "5"
        self.exclude("5")
        self.g.LoadMediaRoomIDsFromProperty()
        self.assertEqual(self.ids("MEDIA_ROOM"), [])
        self.g.Properties["Excluded Device IDs (comma separated)"] = ""
        self.g.OnPropertyChanged("Excluded Device IDs (comma separated)")
        self.assertEqual(self.ids("MEDIA_ROOM"), [5])
        self.assertIsNotNone(self.mock.published["homeassistant/media_player/control4_room_5/config"])

    def test_known_ids_do_not_refresh_the_driver_cache(self):
        self.lua.execute("""
            local original = RefreshDriverExclusions
            mock.refreshes = 0
            function RefreshDriverExclusions()
                mock.refreshes = mock.refreshes + 1
                return original()
            end
        """)
        self.g.Properties["Excluded Driver Files (comma separated)"] = "hue.c4z"
        self.g.ApplyDeviceExclusions()
        self.assertEqual(self.mock.refreshes, 1)
        self.g.EnsureDeviceExclusionsKnown(10)
        self.g.EnsureDeviceExclusionsKnown(11)
        self.assertEqual(self.mock.refreshes, 1)
        self.g.EnsureDeviceExclusionsKnown(999)
        self.assertEqual(self.mock.refreshes, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

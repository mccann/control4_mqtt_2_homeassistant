-- Run from the project directory with: lua tests/cover_test.lua
Properties = {["Debug Mode"] = "Off"}
local vars = {[501] = {[1001] = "1", [1004] = "10"}, [502] = {[1000] = "1"}}
local names = {[501] = "Bedroom Shade", [502] = "Kitchen Shade"}
local listeners, commands, published = {}, {}, {}
local setup501 = '<blind_setup><can_stop_click>true</can_stop_click><has_level>true</has_level><level_discrete_control>true</level_discrete_control><levels minimum="10" maximum="30"><level name="Closed" level="10"/><level name="Open" level="30"/></levels></blind_setup>'
local setup502 = "<blind_setup></blind_setup>"
C4 = setmetatable({}, {__index = function() return function() end end})
function C4:GetDevicesByC4iName(name)
    if name == "blind.c4i" then return {[501] = {}, [502] = {}} end
    return {}
end
function C4:GetDevices() return {[501] = {}, [502] = {}} end
function C4:GetDeviceDisplayName(id) return names[id] end
function C4:GetDeviceVariable(id, var) return vars[id] and vars[id][var] end
function C4:SendUIRequest(id, cmd)
    if cmd == "GET_SETUP" then
        if id == 501 then return setup501 end
        return setup502
    end
end
-- Fixed fixtures for the standalone Lua test. The Python tests use ElementTree.
function C4:ParseXml(xml)
    if xml == setup502 then return {Name = "blind_setup", ChildNodes = {}} end
    assert(xml == setup501)
    return {Name = "blind_setup", ChildNodes = {
        {Name = "can_stop_click", Value = "true"},
        {Name = "has_level", Value = "true"},
        {Name = "level_discrete_control", Value = "true"},
        {Name = "levels", Attributes = {minimum = "10", maximum = "30"}, ChildNodes = {
            {Name = "level", Attributes = {name = "Closed", level = "10"}},
            {Name = "level", Attributes = {name = "Open", level = "30"}}
        }}
    }}
end
function C4:RegisterVariableListener(id, var) listeners[id .. ":" .. var] = true end
function C4:UnregisterVariableListener(id, var) listeners[id .. ":" .. var] = nil end
function C4:SendToDevice(id, cmd, params) table.insert(commands, {id = id, cmd = cmd, params = params}) end
local file = assert(io.open("driver.lua", "r"))
local source = file:read("*a")
file:close()
assert(load(source .. "\nfunction testConnect() gMQTTConnected = true end"))()
function PublishMQTT(topic, payload) published[topic] = payload; return true end
testConnect()
assert(DiscoverAllDevices("COVER"))
assert(listeners["501:1004"] and listeners["502:1000"])
assert(published["homeassistant/cover/control4_501/state"] == "closed")
assert(published["homeassistant/cover/control4_501/position"] == "0")
assert(published["homeassistant/cover/control4_501/config"]:find("set_position_topic"))
assert(not published["homeassistant/cover/control4_502/config"]:find("set_position_topic"))
vars[501] = {[1004] = "20", [1008] = "1"}
OnWatchedVariableChanged(501, 1004, "20")
assert(published["homeassistant/cover/control4_501/state"] == "opening")
assert(published["homeassistant/cover/control4_501/position"] == "50")
HandleMQTTCommand("homeassistant/cover/control4_501/position/set", "75")
assert(commands[#commands].id == 501 and commands[#commands].cmd == "SET_LEVEL_TARGET" and commands[#commands].params.LEVEL_TARGET == 25)
HandleMQTTCommand("homeassistant/cover/control4_501/set", "OPEN")
assert(commands[#commands].params.LEVEL_TARGET == 30)
HandleMQTTCommand("homeassistant/cover/control4_501/set", "CLOSE")
assert(commands[#commands].params.LEVEL_TARGET == 10)
HandleMQTTCommand("homeassistant/cover/control4_501/set", "STOP")
assert(commands[#commands].cmd == "STOP")
local count = #commands
HandleMQTTCommand("homeassistant/cover/control4_502/position/set", "50")
HandleMQTTCommand("homeassistant/cover/control4_502/set", "STOP")
HandleMQTTCommand("homeassistant/cover/control4_501/position/set", "101")
HandleMQTTCommand("homeassistant/cover/control4_999/set", "OPEN")
assert(#commands == count)
names[502] = nil
CleanupDeletedDevices()
assert(#GetMonitoredList("COVER") == 1 and not listeners["502:1000"])
assert(published["homeassistant/cover/control4_502/config"] == "")
print("Cover tests passed")

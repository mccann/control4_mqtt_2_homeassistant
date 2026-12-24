-- Run from the project directory with: lua tests/discovery_cache_test.lua
Properties = {["Debug Mode"] = "Off"}
C4 = setmetatable({}, {__index = function() return function() end end})
local file = assert(io.open("driver.lua", "r"))
local source = file:read("*a")
file:close()
assert(load(source .. "\n" .. [[
function TestConnect()
    gMQTTConnected = true
end
]]))()

local sent = {}
function SendToBroker(packet) table.insert(sent, packet) end
function UpdateStatsProperties() end
TestConnect()
local topic = "homeassistant/light/control4_501/config"
local first = EncodeJSON({name = "Shade", nested = {a = 1, b = 2}})
local second = EncodeJSON({nested = {b = 2, a = 1}, name = "Shade"})
assert(first == second)
assert(PublishMQTT(topic, first, 1, true) and #sent == 1)
assert(PublishMQTT(topic, second, 1, true) and #sent == 1)
assert(PublishMQTT(topic, "changed", 1, true) and #sent == 2)
assert(PublishMQTT(topic, "", 1, true) and #sent == 3)
assert(PublishMQTT(topic, "changed", 1, true) and #sent == 4)
function RepublishDiscoveryAndStates() end
HandleHomeAssistantStatus("online", false)
local count = #sent
assert(PublishMQTT(topic, "changed", 1, true) and #sent == count + 1)
print("Discovery cache tests passed")

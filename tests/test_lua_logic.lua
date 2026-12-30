-- Standalone desktop Lua 5.4 unit tests for playdate/source/logic.lua
-- Run with: lua5.4 tests/test_lua_logic.lua

package.path = "playdate/source/?.lua;" .. package.path
local Logic = require("logic")

local function assertEq(actual, expected, label)
    if actual ~= expected then
        error(string.format("FAIL [%s]: expected %s, got %s", label, tostring(expected), tostring(actual)))
    end
end

-- 1. Markup escaping
assertEq(Logic.escapeMarkup("A *bold* and _italic_ test"), "A **bold** and __italic__ test", "escapeMarkup")

-- 2. Clock sanity & relative age
local now = 1798617600 -- 2026-12-30 UTC
assertEq(Logic.isClockPlausible(now), true, "clock valid")
assertEq(Logic.isClockPlausible(946684800), false, "clock year 2000 invalid")
assertEq(Logic.isClockPlausible(2500000000), false, "clock far future invalid")
assertEq(Logic.formatRelativeAge(now - 7200, now), "2h ago", "2h ago")
assertEq(Logic.formatRelativeAge(now - 7200, 946684800), "Recent", "unset clock age")

-- 3. Expiry boundary (14 days = 1209600s)
assertEq(Logic.isStoryExpired({ timestamp = now - 1209599 }, now), false, "1s before expiry")
assertEq(Logic.isStoryExpired({ timestamp = now - 1209600 }, now), true, "exact expiry")
assertEq(Logic.isStoryExpired({ timestamp = now - 2000000 }, 946684800), false, "unset clock never prunes")

-- 4. Daily Shoe vs Back Issues partition
local stories = {
    { id = "261230-00000001", topic = "World", edition_date = "2026-12-30", timestamp = now - 600 },
    { id = "261230-00000002", topic = "Tech",  edition_date = "2026-12-30", timestamp = now - 600 },
    { id = "261229-00000003", topic = "Science", edition_date = "2026-12-29", timestamp = now - 86400 },
}
local daily, back = Logic.partitionPools(stories, { ["261230-00000002"] = true }, now)
assertEq(#daily, 1, "daily unread count")
assertEq(daily[1].id, "261230-00000001", "daily unread id")
assertEq(#back, 1, "back issues count")

-- 5. Roulette slice normalization (exact 360 deg even with extreme skew)
local slices = Logic.computeRouletteSlices({
    { topic = "World", short = "WLD", count = 99 },
    { topic = "Tech",  short = "TCH", count = 1 },
    { topic = "Sports", short = "SPT", count = 1 },
}, 28)
assertEq(#slices, 3, "3 slices")
assertEq(slices[3].endAngle, 360.0, "ends exactly at 360")
assert(slices[2].span >= 28.0, "minimum slice angle enforced")

-- 6. Craps empty topic fallback -> Wildcard
local resEmpty = Logic.resolveCrapsRoll(4, { World = { stories[1] }, Sports = {} }, { stories[1] })
assertEq(resEmpty.isWildcard, true, "empty Sports falls back to Wildcard")
assertEq(resEmpty.fellBack, true, "fellBack flag set")

-- 7. Slots outcomes
assertEq(Logic.resolveSlotsOutcome("Tech", "Tech", "Tech").kind, "jackpot", "3 of a kind")
assertEq(Logic.resolveSlotsOutcome("World", "Tech", "World").kind, "match", "2 of a kind")
assertEq(Logic.resolveSlotsOutcome("World", "Tech", "Sports").kind, "pick", "3 distinct -> pick")

print("ALL LUA LOGIC TESTS PASSED")

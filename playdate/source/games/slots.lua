-- Headline Slots: crank-pull one-armed bandit with three curved reels of topic symbols.
-- 3-of-a-kind or 2-of-a-kind deals from the matched topic; 3 distinct topics let the player pick!

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"
import "ui"

local gfx <const> = playdate.graphics

Slots = {}

-- Geometry must match DRUMS/DW/DH/PHASES in playdate/art/build_art.py.
local REEL_X <const> = { 61, 143, 225 }
local REEL_Y <const> = 72
local REEL_W <const> = 72
local REEL_H <const> = 92
local SYMBOL_STEPS <const> = 12        -- baked sub-positions between two symbols
local SYMBOL_REACH <const> = 19        -- baked steps either side of the payline
local SYMBOL_FRAMES <const> = 39

local PULL_TIME <const> = 0.32         -- automatic lever pull when A is pressed
local LOCK_AT <const> = { 0.70, 1.25, 1.80 }
local TEASE_LOCK <const> = 2.15        -- last reel crawls when the first two already match
local TEASE_FROM <const> = 1.35
local REEL_SPEED <const> = 15          -- symbols per second
local CRAWL_SPEED <const> = 4.5
local BLUR_SPEED <const> = 7
local MATCH_TIME <const> = 1.35
local JACKPOT_TIME <const> = 2.1

local SIGN_SLOTS <const>, SIGN_MATCH <const>, SIGN_JACKPOT <const>, SIGN_PICK <const> = 1, 2, 3, 4

Slots.phase = "READY"      -- READY | SPINNING | PICK | LANDED
Slots.reelTopics = { "World", "Tech", "Science" }
Slots.targetTopics = { "World", "Tech", "Science" }
Slots.reelLocked = { true, true, true }
Slots.reelPos = { 0, 0, 0 }            -- symbol position on the payline
Slots.reelSpeed = { 0, 0, 0 }
Slots.reelTarget = { 0, 0, 0 }
Slots.lockedAt = { -9, -9, -9 }
Slots.lockTimes = { 0.70, 1.25, 1.80 }
Slots.tease = false
Slots.spinTime = 0                     -- seconds since the lever let go (negative while pulling)
Slots.leverPull = 0                    -- 0 upright .. 1 fully pulled
Slots.leverNotch = 0
Slots.landTimer = 0
Slots.landTotal = 0
Slots.outcome = nil
Slots.selectedReel = 2
Slots.frozenPool = {}
Slots.activeTopicList = {}
Slots.strips = { {}, {}, {} }
Slots.lastKeptId = nil
Slots.onPickStory = nil
Slots.onExit = nil

-- Each reel carries the active topics in its own order, like a real machine.
local function buildStrips()
    local list = Slots.activeTopicList
    local n = #list
    for r = 1, 3 do
        local strip = {}
        for i = 1, n do
            local k = (r == 2) and (n - i) or (i - 1 + (r - 1))
            strip[i] = list[k % n + 1]
        end
        Slots.strips[r] = strip
    end
end

local function stripIndex(r, topic)
    local strip = Slots.strips[r]
    for i = 1, #strip do
        if strip[i] == topic then
            return i - 1
        end
    end
    return 0
end

function Slots.refreshPool()
    local pool = Store.getActivePool()
    Slots.frozenPool = {}
    for i = 1, #pool do
        Slots.frozenPool[i] = pool[i]
    end
    local active = Logic.groupByTopic(Slots.frozenPool)
    Slots.activeTopicList = {}
    for i = 1, #active do
        Slots.activeTopicList[i] = active[i].topic
    end
    if #Slots.activeTopicList > 0 then
        buildStrips()
        for r = 1, 3 do
            Slots.reelTopics[r] = Slots.activeTopicList[((r - 1) % #Slots.activeTopicList) + 1]
            Slots.reelPos[r] = stripIndex(r, Slots.reelTopics[r])
            Slots.reelSpeed[r] = 0
            Slots.reelLocked[r] = true
            Slots.lockedAt[r] = -9
        end
    end
end

function Slots.enter(onPickStory, onExit, lastKeptId)
    Slots.onPickStory = onPickStory
    Slots.onExit = onExit
    Slots.lastKeptId = lastKeptId
    Slots.phase = "READY"
    Slots.leverPull = 0
    Slots.leverNotch = 0
    Slots.outcome = nil
    Slots.selectedReel = 2
    UI.clearCoins()
    Slots.refreshPool()
    -- Flush accumulated crank change from previous scene.
    playdate.getCrankChange()
end

function Slots.exit()
    Slots.phase = "READY"
    Slots.leverPull = 0
    UI.clearCoins()
    Audio.stopLoop("whirr")
end

function Slots.isBusy()
    return Slots.phase ~= "READY"
end

local function randomActiveTopic()
    local n = #Slots.activeTopicList
    if n == 0 then
        return "World"
    end
    return Slots.activeTopicList[math.random(1, n)]
end

-- Symbols still to pass before reel r locks, t seconds after release.
local function remaining(r, t)
    local lockAt = Slots.lockTimes[r]
    if t >= lockAt then
        return 0, 0
    end
    if r < 3 or not Slots.tease then
        return (lockAt - t) * REEL_SPEED, REEL_SPEED
    end
    local span = lockAt - TEASE_FROM
    local slope = (REEL_SPEED - CRAWL_SPEED) / span
    if t < TEASE_FROM then
        return (TEASE_FROM - t) * REEL_SPEED + span * (CRAWL_SPEED + slope * span / 2), REEL_SPEED
    end
    local d = lockAt - t
    return d * (CRAWL_SPEED + slope * d / 2), CRAWL_SPEED + slope * d
end

-- withPull: play the automatic lever pull first (A button). The crank has already pulled it.
local function launchSpin(withPull)
    if #Slots.activeTopicList == 0 or Slots.phase ~= "READY" then
        return
    end
    for r = 1, 3 do
        Slots.targetTopics[r] = randomActiveTopic()
        Slots.reelTarget[r] = stripIndex(r, Slots.targetTopics[r])
        Slots.reelLocked[r] = false
        Slots.lockTimes[r] = LOCK_AT[r]
    end
    Slots.tease = #Slots.activeTopicList > 1 and Slots.targetTopics[1] == Slots.targetTopics[2]
    if Slots.tease then
        Slots.lockTimes[3] = TEASE_LOCK
    end
    Slots.spinTime = withPull and -PULL_TIME or 0
    Slots.released = false
    Slots.outcome = nil
    Slots.phase = "SPINNING"
end

local function openTopicStory(topic)
    local story = Store.pickRandomStoryFromTopic(Slots.frozenPool, topic, Slots.lastKeptId)
    Slots.phase = "READY"
    if story and Slots.onPickStory then
        Slots.onPickStory(story)
    elseif Slots.onExit then
        Slots.onExit()
    end
end

-- One ratchet click per notch as the lever comes down.
local function ratchet()
    local notch = math.floor(Slots.leverPull * 9)
    if notch > Slots.leverNotch then
        Audio.play("ratchet", 0.7 + notch * 0.03, 0.9 + notch * 0.035)
    end
    Slots.leverNotch = notch
end

local function lockReel(r)
    Slots.reelLocked[r] = true
    Slots.reelTopics[r] = Slots.targetTopics[r]
    Slots.reelPos[r] = Slots.reelTarget[r]
    Slots.reelSpeed[r] = 0
    Slots.lockedAt[r] = Slots.spinTime
    Audio.play(r == 3 and "lockfinal" or "lock", 1, r == 2 and 1.06 or 1)
    UI.shake(r == 3 and 2 or 1, 70)
end

local function settle()
    Audio.stopLoop("whirr")
    Slots.outcome = Logic.resolveSlotsOutcome(Slots.reelTopics[1], Slots.reelTopics[2], Slots.reelTopics[3])
    if Slots.outcome.kind == "pick" then
        Slots.phase = "PICK"
        Slots.selectedReel = 2
        Audio.play("ding", 0.7)
        return
    end
    Slots.phase = "LANDED"
    local jackpot = Slots.outcome.kind == "jackpot"
    Slots.landTotal = jackpot and JACKPOT_TIME or MATCH_TIME
    Slots.landTimer = Slots.landTotal
    if jackpot then
        Audio.play("jackpot")
        UI.burstCoins(30, 180, 218, 150)
        UI.shake(3, 160)
    else
        Audio.play("win")
        Audio.play("coins", 0.8)
        UI.burstCoins(9, 180, 218, 100)
    end
end

local function updateSpin(dt)
    Slots.spinTime = Slots.spinTime + dt
    local t = Slots.spinTime

    if t < 0 then                       -- A pressed: the lever pulls itself
        Slots.leverPull = math.max(Slots.leverPull, math.min(1, 1 + t / PULL_TIME))
        ratchet()
        return
    end
    if not Slots.released then
        Slots.released = true
        Slots.leverPull = 1
        Slots.leverNotch = 0
        Audio.play("release")
    end

    local skip = playdate.buttonJustPressed(playdate.kButtonA)
    local allLocked = true
    for r = 1, 3 do
        if not Slots.reelLocked[r] then
            local before = math.floor(Slots.reelPos[r])
            local left, speed = remaining(r, t)
            if left <= 0 or skip then
                lockReel(r)
            else
                allLocked = false
                Slots.reelPos[r] = Slots.reelTarget[r] - left
                Slots.reelSpeed[r] = speed
                if math.floor(Slots.reelPos[r]) ~= before then
                    Audio.play("reeltick", speed < BLUR_SPEED and 2.4 or 0.9, 0.9 + r * 0.06, 28)
                end
            end
        end
    end
    if allLocked then
        settle()
    else
        Audio.loop("whirr", 1)
    end
end

-- Released lever springs up, overshoots a touch and settles.
local function updateLever(dt)
    if Slots.phase == "SPINNING" and Slots.spinTime < 0 then
        return
    end
    if Slots.phase ~= "READY" and Slots.leverPull > 0 then
        Slots.leverPull = math.max(0, Slots.leverPull - dt * 5.5)
    end
end

function Slots.update(dt)
    local clampedDt = math.min(dt, 0.05)
    updateLever(clampedDt)
    UI.updateCoins(clampedDt)

    if #Slots.activeTopicList == 0 then
        if playdate.buttonJustPressed(playdate.kButtonB) and Slots.onExit then
            Audio.play("back")
            Slots.onExit()
        end
        return
    end

    if Slots.phase == "SPINNING" then
        updateSpin(clampedDt)
        return
    end

    Slots.spinTime = Slots.spinTime + clampedDt     -- keeps the lock bounce settling

    if Slots.phase == "LANDED" then
        Slots.landTimer = Slots.landTimer - clampedDt
        if Slots.landTimer <= 0 or playdate.buttonJustPressed(playdate.kButtonA) then
            openTopicStory(Slots.outcome and Slots.outcome.topic or nil)
        end
        return
    end

    if Slots.phase == "PICK" then
        if playdate.buttonJustPressed(playdate.kButtonLeft) then
            Slots.selectedReel = 1
            Audio.play("nav")
        elseif playdate.buttonJustPressed(playdate.kButtonUp) then
            Slots.selectedReel = 2
            Audio.play("nav")
        elseif playdate.buttonJustPressed(playdate.kButtonRight) then
            Slots.selectedReel = 3
            Audio.play("nav")
        elseif playdate.buttonJustPressed(playdate.kButtonA) then
            Audio.play("select")
            openTopicStory(Slots.reelTopics[Slots.selectedReel])
        elseif playdate.buttonJustPressed(playdate.kButtonB) then
            -- Re-arm slots if player wants to spin again instead of picking.
            Slots.phase = "READY"
            Slots.refreshPool()
            playdate.getCrankChange()
            Audio.play("back")
        end
        return
    end

    -- READY phase
    if playdate.buttonJustPressed(playdate.kButtonB) then
        Audio.play("back")
        if Slots.onExit then
            Slots.onExit()
        end
        return
    end

    if playdate.buttonJustPressed(playdate.kButtonA) then
        launchSpin(true)
        return
    end

    -- Pull crank down like a one-armed bandit lever!
    local crankDelta = playdate.getCrankChange()
    if crankDelta > 1.5 then
        Slots.leverPull = math.min(1.0, Slots.leverPull + crankDelta / 90.0)
        ratchet()
        if Slots.leverPull >= 0.85 then
            launchSpin(false)
        end
    elseif Slots.leverPull > 0 then
        Slots.leverPull = math.max(0, Slots.leverPull - clampedDt * 2.2)
        Slots.leverNotch = math.min(Slots.leverNotch, math.floor(Slots.leverPull * 9))
    end
end

local function drawReel(r)
    local x = REEL_X[r]
    if Slots.reelSpeed[r] > BLUR_SPEED then
        UI.table("slots/blur"):drawImage((UI.tick(30) + r * 2) % 6 + 1, x, REEL_Y)
        return
    end
    local strip = Slots.strips[r]
    local n = #strip
    local pos = Slots.reelPos[r]
    local since = Slots.spinTime - Slots.lockedAt[r]
    if Slots.phase ~= "READY" and Slots.reelLocked[r] and since < 0.6 then
        pos = pos + 0.3 * math.exp(-9 * since) * math.sin(26 * since)   -- mechanical overshoot
    end
    local symbols = UI.table("slots/symbols")
    local base = math.floor(pos)
    for j = base - 2, base + 3 do
        local step = math.floor((pos - j) * SYMBOL_STEPS + 0.5)
        if step >= -SYMBOL_REACH and step <= SYMBOL_REACH then
            local row = UI.topicIndex[strip[j % n + 1]] or 1
            symbols:drawImage((row - 1) * SYMBOL_FRAMES + step + SYMBOL_REACH + 1, x, REEL_Y)
        end
    end
end

local function drawStatus(str, lit)
    gfx.setColor(gfx.kColorBlack)
    gfx.fillRect(72, 180, 216, 20)
    gfx.setColor(gfx.kColorWhite)
    if lit then
        gfx.fillRect(74, 182, 212, 16)
    else
        gfx.drawRect(74, 182, 212, 16)
    end
    UI.text(str, 180, 185, "bold", lit and "black" or "white", UI.CENTER)
end

function Slots.draw()
    local landed = Slots.phase == "LANDED" and Slots.outcome ~= nil
    local jackpot = landed and Slots.outcome.kind == "jackpot"

    local cabinet
    if jackpot then
        cabinet = UI.calm and 4 or (UI.tick(9) % 4 + 4)
    else
        cabinet = UI.tick(landed and 18 or 10) % 3 + 1
    end
    UI.table("slots/cabinet"):drawImage(cabinet, 0, 0)

    local sign = SIGN_SLOTS
    if jackpot then
        sign = SIGN_JACKPOT
    elseif landed then
        sign = SIGN_MATCH
    elseif Slots.phase == "PICK" then
        sign = SIGN_PICK
    end
    UI.table("slots/sign"):drawImage(sign, 84, 15)

    if #Slots.activeTopicList == 0 then
        UI.drawEmptyTable()
        return
    end

    for r = 1, 3 do
        drawReel(r)
    end

    -- Payline ticks at the edge of each window.
    gfx.setColor(gfx.kColorBlack)
    for r = 1, 3 do
        gfx.drawLine(REEL_X[r], 118, REEL_X[r] + 4, 118)
        gfx.drawLine(REEL_X[r] + REEL_W - 5, 118, REEL_X[r] + REEL_W - 1, 118)
    end

    if landed and UI.blink(9) then
        gfx.setLineWidth(3)
        for r = 1, 3 do
            if Slots.reelTopics[r] == Slots.outcome.topic then
                gfx.drawRect(REEL_X[r] + 2, 87, REEL_W - 4, 62)
            end
        end
        gfx.setLineWidth(1)
    elseif Slots.phase == "PICK" then
        for r = 1, 3 do
            if r == Slots.selectedReel then
                gfx.setColor(gfx.kColorBlack)
                gfx.setLineWidth(4)
                gfx.drawRect(REEL_X[r] + 2, REEL_Y + 2, REEL_W - 4, REEL_H - 4)
                gfx.setLineWidth(1)
            else
                gfx.setColor(gfx.kColorBlack)
                gfx.setDitherPattern(0.5, gfx.image.kDitherTypeBayer4x4)
                gfx.fillRect(REEL_X[r], REEL_Y, REEL_W, REEL_H)
            end
        end
        gfx.setColor(gfx.kColorBlack)
    end

    UI.drawCoins()

    if landed then
        local times = jackpot and " x3" or " x2"
        drawStatus(string.upper(Slots.outcome.topic) .. times, UI.blink(9))
    elseif Slots.phase == "PICK" then
        drawStatus(string.upper(Slots.reelTopics[Slots.selectedReel]) .. "?", false)
        UI.hint("LEFT / UP / RIGHT     A  READ", 180, 203)
        gfx.setColor(gfx.kColorBlack)           -- B re-arms the reels here, so relabel its key tag
        gfx.fillRect(23, 222, 46, 13)
        UI.text("AGAIN", 24, 224, "bold", "white")
    elseif Slots.phase == "SPINNING" then
        if Slots.tease and Slots.reelLocked[2] then
            drawStatus("ONE MORE...", false)
        else
            drawStatus("GOOD LUCK", false)
        end
    else
        drawStatus("CRANK DOWN OR PRESS A", false)
    end

    UI.table("slots/lever"):drawImage(math.floor(Slots.leverPull * 15 + 0.5) + 1, 328, 32)
end

return Slots

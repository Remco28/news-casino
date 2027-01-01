-- Headline Craps: accelerometer delta shake (with A-button fallback) rolling 2d6
-- mapped to balanced 6-topic odds + Wildcard on 2 & 12.
-- Strictly manages playdate.startAccelerometer() / stopAccelerometer() lifecycle.

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"
import "ui"

local gfx <const> = playdate.graphics

Craps = {}

local SHAKE_DELTA_THRESHOLD <const> = 1.35
local SHAKE_COOLDOWN_MS <const> = 1100
local RATTLE_DELTA <const> = 0.35       -- gentle movement already clacks the dice in hand
local HAND_TIME <const> = 0.5           -- shake in hand before an A-button throw
local THROW_TIME <const> = 1.75
local THROW_FRAMES <const> = 30
local BOUNCES <const> = 3.25
local LAND_TIME <const> = 1.5
local WILD_TIME <const> = 2.0
local PLATE_DELAY <const> = 0.2

-- Per die: hand position, resting place and how wide the throw swings.
local HAND <const> = { { 324, 180 }, { 358, 172 } }
local REST <const> = { { 150, 172 }, { 226, 180 } }
local SWING <const> = { 66, 11 }

-- Table boxes left to right; centres printed by playdate/art/build_art.py.
local BOXES <const> = {
    { topic = "Local", cx = 36 }, { topic = "Science", cx = 102 }, { topic = "Tech", cx = 167 },
    { topic = "World", cx = 233 }, { topic = "Politics", cx = 299 }, { topic = "Business", cx = 364 },
}

Craps.phase = "READY"      -- READY | ROLLING | LANDED
Craps.die1 = 3
Craps.die2 = 4
Craps.finalDie1 = 3
Craps.finalDie2 = 4
Craps.rollTime = 0         -- negative while shaking in hand, then seconds since release
Craps.rattleTick = 0
Craps.landTimer = 0
Craps.landTotal = 0
Craps.lastShakeMs = 0
Craps.prevAx = nil
Craps.prevAy = nil
Craps.prevAz = nil
Craps.jolt = 0             -- how hard the dice are being shaken right now
Craps.accelActive = false

Craps.frozenPool = {}
Craps.byTopic = {}
Craps.result = nil
Craps.lastKeptId = nil
Craps.onPickStory = nil
Craps.onExit = nil

local bounced = { 0, 0 }

local function startAccel()
    Craps.prevAx, Craps.prevAy, Craps.prevAz = nil, nil, nil
    if playdate.startAccelerometer and not Craps.accelActive then
        playdate.startAccelerometer()
        Craps.accelActive = true
    end
end

local function stopAccel()
    Craps.prevAx, Craps.prevAy, Craps.prevAz = nil, nil, nil
    if playdate.stopAccelerometer and Craps.accelActive then
        playdate.stopAccelerometer()
        Craps.accelActive = false
    end
end

function Craps.refreshPool()
    local pool = Store.getActivePool()
    Craps.frozenPool = {}
    for i = 1, #pool do
        Craps.frozenPool[i] = pool[i]
    end
    local _, byTopic = Logic.groupByTopic(Craps.frozenPool)
    Craps.byTopic = byTopic
end

function Craps.enter(onPickStory, onExit, lastKeptId)
    Craps.onPickStory = onPickStory
    Craps.onExit = onExit
    Craps.lastKeptId = lastKeptId
    Craps.phase = "READY"
    Craps.result = nil
    Craps.rollTime = 0
    Craps.landTimer = 0
    Craps.jolt = 0
    UI.clearCoins()
    Craps.refreshPool()
    startAccel()
end

function Craps.exit()
    stopAccel()
    UI.clearCoins()
    Craps.phase = "READY"
end

function Craps.onLock()
    stopAccel()
end

function Craps.onUnlock()
    if Craps.phase == "READY" then
        startAccel()
    end
end

function Craps.isBusy()
    return Craps.phase == "ROLLING" or Craps.phase == "LANDED"
end

-- fromHand: include the in-hand shake first (A button). A real shake has already happened.
local function startRoll(fromHand)
    if #Craps.frozenPool == 0 or Craps.phase ~= "READY" then
        return
    end
    Craps.finalDie1 = math.random(1, 6)
    Craps.finalDie2 = math.random(1, 6)
    Craps.rollTime = fromHand and -HAND_TIME or 0
    Craps.rattleTick = 0
    Craps.thrown = false
    Craps.result = nil
    Craps.phase = "ROLLING"
    Craps.lastShakeMs = playdate.getCurrentTimeMilliseconds()
    bounced[1], bounced[2] = 0, 0
    stopAccel()
end

local function landDice()
    Craps.die1 = Craps.finalDie1
    Craps.die2 = Craps.finalDie2
    Craps.rollTime = THROW_TIME
    Craps.result = Logic.resolveCrapsRoll(Craps.die1 + Craps.die2, Craps.byTopic, Craps.frozenPool)
    Craps.phase = "LANDED"
    if Craps.result.isWildcard and not Craps.result.fellBack then
        Craps.landTotal = WILD_TIME
        Audio.play("jackpot")
        UI.burstCoins(26, 200, 214, 170)
        UI.shake(3, 160)
    else
        Craps.landTotal = LAND_TIME
        Audio.play("win")
    end
    Craps.landTimer = Craps.landTotal
end

local function dealStory()
    local topic = Craps.result and Craps.result.resolvedTopic or nil
    local story = Store.pickRandomStoryFromTopic(Craps.frozenPool, topic, Craps.lastKeptId)
    Craps.phase = "READY"
    if story and Craps.onPickStory then
        Craps.onPickStory(story)
    elseif Craps.onExit then
        Craps.onExit()
    end
end

-- Progress 0..1 of die i through the throw; the second die trails slightly.
local function throwProgress(i)
    local lag = 0.05 * (i - 1)
    return math.max(0, math.min(1, (Craps.rollTime - lag) / (THROW_TIME - 0.05)))
end

local function updateRoll(dt)
    Craps.rollTime = Craps.rollTime + dt

    if Craps.rollTime < 0 then
        Craps.rattleTick = Craps.rattleTick - dt
        if Craps.rattleTick <= 0 then
            Craps.rattleTick = 0.055
            Audio.diceRattle(0.9)
        end
        return
    end
    if not Craps.thrown then
        Craps.thrown = true
        Audio.play("throw")
    end

    if playdate.buttonJustPressed(playdate.kButtonA) then   -- A skips the tumble
        Audio.play("felt")
        landDice()
        return
    end

    for i = 1, 2 do
        local hit = math.floor(throwProgress(i) * BOUNCES)
        if hit > bounced[i] then
            bounced[i] = hit
            Audio.play("felt", 1.05 - 0.27 * hit, 0.94 + 0.1 * i)
            if hit == 1 then
                UI.shake(2, 60)
            end
        end
    end
    if Craps.rollTime >= THROW_TIME then
        landDice()
    end
end

function Craps.update(dt)
    local clampedDt = math.min(dt, 0.05)
    UI.updateCoins(clampedDt)
    Craps.jolt = math.max(0, Craps.jolt - clampedDt * 5)

    if #Craps.frozenPool == 0 then
        if playdate.buttonJustPressed(playdate.kButtonB) and Craps.onExit then
            Audio.play("back")
            Craps.onExit()
        end
        return
    end

    if Craps.phase == "ROLLING" then
        updateRoll(clampedDt)
        return
    end

    if Craps.phase == "LANDED" then
        Craps.landTimer = Craps.landTimer - clampedDt
        if Craps.landTimer <= 0 or playdate.buttonJustPressed(playdate.kButtonA) then
            dealStory()
        end
        return
    end

    -- READY phase: check Back, A button, or accelerometer delta shake.
    if playdate.buttonJustPressed(playdate.kButtonB) then
        Audio.play("back")
        if Craps.onExit then
            Craps.onExit()
        end
        return
    end

    if playdate.buttonJustPressed(playdate.kButtonA) then
        startRoll(true)
        return
    end

    if Craps.accelActive and playdate.readAccelerometer then
        local ax, ay, az = playdate.readAccelerometer()
        if ax and ay and az then
            if Craps.prevAx ~= nil then
                local delta = math.abs(ax - Craps.prevAx) + math.abs(ay - Craps.prevAy) + math.abs(az - Craps.prevAz)
                local nowMs = playdate.getCurrentTimeMilliseconds()
                if delta > SHAKE_DELTA_THRESHOLD and (nowMs - Craps.lastShakeMs) > SHAKE_COOLDOWN_MS then
                    startRoll(false)
                    return
                elseif delta > RATTLE_DELTA then
                    Craps.jolt = math.min(1, delta)
                    Audio.play("rattle" .. math.random(1, 3), 0.5 + delta * 0.4, 1, 60)
                end
            end
            Craps.prevAx, Craps.prevAy, Craps.prevAz = ax, ay, az
        end
    end
end

-- Returns ground x, ground y, height and tumble frame for die i.
local function diePose(i)
    local hand, rest = HAND[i], REST[i]
    if Craps.phase == "READY" or (Craps.phase == "ROLLING" and Craps.rollTime < 0) then
        local t = playdate.getCurrentTimeMilliseconds() / 1000
        local shake = (Craps.phase == "ROLLING") and 1 or Craps.jolt
        local x = hand[1] + math.sin(t * 46 + i * 2) * 7 * shake
        local y = hand[2] + math.cos(t * 39 + i) * 6 * shake
        local z = 10 + math.sin(t * 2.2 + i) * 2 + math.abs(math.sin(t * 41 + i)) * 14 * shake
        local frame = 1
        if shake > 0.15 then
            frame = math.floor(t * 20 + i * 3) % 10 + 1
        end
        return x, y + 24, z + 24, frame
    end
    local d = throwProgress(i)
    local e = 1 - (1 - d) ^ 2.1
    local arc = math.sin(d * math.pi)
    local x = hand[1] * (1 - e) + rest[1] * e - arc * SWING[i]
    local y = 190 * (1 - e) + rest[2] * e - 26 * arc
    local z = (d < 1) and math.abs(math.sin(d * BOUNCES * math.pi)) * 70 * (1 - d) ^ 1.35 or 0
    return x, y, z, math.floor(d * (THROW_FRAMES - 1) + 0.5) + 1
end

local function dieTable(i)
    local value
    if Craps.phase == "READY" then
        value = (i == 1) and Craps.die1 or Craps.die2
    else
        value = (i == 1) and Craps.finalDie1 or Craps.finalDie2
    end
    return UI.table("craps/die" .. i .. "-" .. value)
end

local function drawDice()
    local shadows = UI.table("craps/shadow")
    local pose = {}
    for i = 1, 2 do
        local x, y, z, frame = diePose(i)
        pose[i] = { x, y - z, frame }
        shadows:drawImage(math.min(5, math.floor(z / 14) + 1), math.floor(x + z * 0.25) - 35, math.floor(y) + 4)
        if Craps.phase == "ROLLING" and Craps.rollTime > 0.05 and Craps.rollTime < 0.8 then
            gfx.setColor(gfx.kColorWhite)
            for k = 0, 2 do                       -- speed lines
                gfx.drawLine(x + 38 + k * 3, y - z + k * 9 - 10, x + 64 + k * 8, y - z + k * 11 - 6)
            end
        end
    end
    local first = (pose[1][2] <= pose[2][2]) and 1 or 2
    for n = 1, 2 do
        local i = (n == 1) and first or (3 - first)
        dieTable(i):drawImage(pose[i][3], math.floor(pose[i][1]) - 43, math.floor(pose[i][2]) - 43)
    end
end

local function drawBoxes()
    local winner = Craps.phase == "LANDED" and Craps.result and not Craps.result.isWildcard and Craps.result.resolvedTopic or nil
    for i = 1, #BOXES do
        local b = BOXES[i]
        local bucket = Craps.byTopic[b.topic]
        local count = bucket and #bucket or 0
        UI.text(string.upper(b.topic), b.cx, 79, "small", "white", UI.CENTER)
        if count == 0 then
            -- Nothing left to deal here: the box goes dark and its rolls play as wild.
            gfx.setColor(gfx.kColorBlack)
            gfx.setDitherPattern(0.4, gfx.image.kDitherTypeBayer4x4)
            gfx.fillRect(b.cx - 27, 29, 54, 61)
            gfx.setColor(gfx.kColorBlack)
        end
        if winner == b.topic and UI.blink(9) then
            gfx.setColor(gfx.kColorXOR)
            local l0, r0 = 10 + (i - 1) * 63.4 + 3, 10 + i * 63.4 - 3
            local l1, r1 = -4 + (i - 1) * 68 + 3, -4 + i * 68 - 3
            gfx.fillPolygon(l0, 27, r0, 27, r1, 91, l1, 91)
            gfx.setColor(gfx.kColorBlack)
        end
    end
    if winner then
        local age = Craps.landTotal - Craps.landTimer
        local drop = 36 * (1 - math.min(1, age / 0.16))
        for i = 1, #BOXES do
            if BOXES[i].topic == winner then
                UI.image("craps/puck"):draw(math.min(368, BOXES[i].cx + 6), 42 - math.floor(drop))
            end
        end
    end
end

function Craps.draw()
    UI.image("craps/table"):draw(0, 0)
    local landed = Craps.phase == "LANDED" and Craps.result ~= nil
    local flash = landed and UI.blink(9)
    UI.table("craps/rail"):drawImage(flash and 4 or (UI.tick(10) % 3 + 1), 0, 0)

    if #Craps.frozenPool == 0 then
        UI.drawEmptyTable()
        return
    end

    drawBoxes()
    drawDice()
    UI.drawCoins()

    if landed then
        if Craps.landTotal - Craps.landTimer > PLATE_DELAY then
            local total = Craps.die1 + Craps.die2
            UI.image("craps/plate"):draw(264, 142)
            UI.table("craps/numbers"):drawImage(total - 1, 266, 149)
            local top, name = "PAYS", string.upper(Craps.result.resolvedTopic or "")
            if Craps.result.fellBack then
                top, name = "EMPTY BOX", "WILD!"
            elseif Craps.result.isWildcard then
                top, name = "JACKPOT", "WILD!"
            end
            UI.text(top, 316, 156, "small", "white")
            UI.text(name, 316, 173, "bold", "white")
        end
    elseif Craps.phase == "READY" then
        UI.hint("SHAKE IT, OR PRESS A", 190, 218)
    end
end

return Craps

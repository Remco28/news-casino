-- Headline Craps: accelerometer delta shake (with A-button fallback) rolling 2d6
-- mapped to balanced 6-topic odds + Wildcard on 2 & 12.
-- Strictly manages playdate.startAccelerometer() / stopAccelerometer() lifecycle.

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"

local gfx <const> = playdate.graphics

Craps = {}

local SHAKE_DELTA_THRESHOLD <const> = 1.35
local SHAKE_COOLDOWN_MS <const> = 1100
local ROLL_DURATION <const> = 0.78

Craps.phase = "READY"      -- READY | ROLLING | LANDED
Craps.die1 = 3
Craps.die2 = 4
Craps.finalDie1 = 3
Craps.finalDie2 = 4
Craps.rollTimer = 0
Craps.tumbleTick = 0
Craps.landTimer = 0
Craps.lastShakeMs = 0
Craps.prevAx = nil
Craps.prevAy = nil
Craps.prevAz = nil
Craps.accelActive = false

Craps.frozenPool = {}
Craps.byTopic = {}
Craps.result = nil
Craps.lastKeptId = nil
Craps.onPickStory = nil
Craps.onExit = nil

-- Relative pip coordinates (0..1) inside a square die face.
local PIP_LAYOUTS <const> = {
    [1] = { { 0.5, 0.5 } },
    [2] = { { 0.25, 0.25 }, { 0.75, 0.75 } },
    [3] = { { 0.25, 0.25 }, { 0.5, 0.5 }, { 0.75, 0.75 } },
    [4] = { { 0.25, 0.25 }, { 0.75, 0.25 }, { 0.25, 0.75 }, { 0.75, 0.75 } },
    [5] = { { 0.25, 0.25 }, { 0.75, 0.25 }, { 0.5, 0.5 }, { 0.25, 0.75 }, { 0.75, 0.75 } },
    [6] = { { 0.25, 0.22 }, { 0.75, 0.22 }, { 0.25, 0.5 }, { 0.75, 0.5 }, { 0.25, 0.78 }, { 0.75, 0.78 } },
}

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
    Craps.rollTimer = 0
    Craps.landTimer = 0
    Craps.refreshPool()
    startAccel()
end

function Craps.exit()
    stopAccel()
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

local function startRoll()
    if #Craps.frozenPool == 0 or Craps.phase ~= "READY" then
        return
    end
    Craps.finalDie1 = math.random(1, 6)
    Craps.finalDie2 = math.random(1, 6)
    Craps.rollTimer = ROLL_DURATION
    Craps.tumbleTick = 0
    Craps.result = nil
    Craps.phase = "ROLLING"
    Craps.lastShakeMs = playdate.getCurrentTimeMilliseconds()
    stopAccel()
    Audio.diceRattle()
end

function Craps.update(dt)
    local clampedDt = math.min(dt, 0.05)

    if #Craps.frozenPool == 0 then
        if playdate.buttonJustPressed(playdate.kButtonB) and Craps.onExit then
            Audio.uiBlip()
            Craps.onExit()
        end
        return
    end

    if Craps.phase == "ROLLING" then
        Craps.rollTimer = Craps.rollTimer - clampedDt
        Craps.tumbleTick = Craps.tumbleTick + clampedDt
        if Craps.tumbleTick >= 0.075 then
            Craps.tumbleTick = 0
            Craps.die1 = math.random(1, 6)
            Craps.die2 = math.random(1, 6)
            Audio.diceRattle()
        end
        if Craps.rollTimer <= 0 then
            Craps.die1 = Craps.finalDie1
            Craps.die2 = Craps.finalDie2
            local total = Craps.die1 + Craps.die2
            Craps.result = Logic.resolveCrapsRoll(total, Craps.byTopic, Craps.frozenPool)
            Craps.phase = "LANDED"
            Craps.landTimer = 0.72
            Audio.winChime()
        end
        return
    end

    if Craps.phase == "LANDED" then
        Craps.landTimer = Craps.landTimer - clampedDt
        if Craps.landTimer <= 0 then
            local topic = Craps.result and Craps.result.resolvedTopic or nil
            local story = Store.pickRandomStoryFromTopic(Craps.frozenPool, topic, Craps.lastKeptId)
            Craps.phase = "READY"
            if story and Craps.onPickStory then
                Craps.onPickStory(story)
            elseif Craps.onExit then
                Craps.onExit()
            end
        end
        return
    end

    -- READY phase: check Back, A button, or accelerometer delta shake.
    if playdate.buttonJustPressed(playdate.kButtonB) then
        Audio.uiBlip()
        if Craps.onExit then
            Craps.onExit()
        end
        return
    end

    if playdate.buttonJustPressed(playdate.kButtonA) then
        startRoll()
        return
    end

    if Craps.accelActive and playdate.readAccelerometer then
        local ax, ay, az = playdate.readAccelerometer()
        if ax and ay and az then
            if Craps.prevAx ~= nil then
                local delta = math.abs(ax - Craps.prevAx) + math.abs(ay - Craps.prevAy) + math.abs(az - Craps.prevAz)
                local nowMs = playdate.getCurrentTimeMilliseconds()
                if delta > SHAKE_DELTA_THRESHOLD and (nowMs - Craps.lastShakeMs) > SHAKE_COOLDOWN_MS then
                    startRoll()
                    return
                end
            end
            Craps.prevAx, Craps.prevAy, Craps.prevAz = ax, ay, az
        end
    end
end

local function drawDie(x, y, size, value)
    gfx.setColor(gfx.kColorBlack)
    gfx.fillRoundRect(x + 3, y + 3, size, size, 8)
    gfx.setColor(gfx.kColorWhite)
    gfx.fillRoundRect(x, y, size, size, 8)
    gfx.setColor(gfx.kColorBlack)
    gfx.setLineWidth(2)
    gfx.drawRoundRect(x, y, size, size, 8)
    gfx.setLineWidth(1)

    local pips = PIP_LAYOUTS[value] or PIP_LAYOUTS[1]
    local r = math.max(4, math.floor(size * 0.085))
    for i = 1, #pips do
        local px = x + math.floor(size * pips[i][1])
        local py = y + math.floor(size * pips[i][2])
        gfx.fillCircleAtPoint(px, py, r)
    end
end

function Craps.draw()
    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(0, 0, 400, 240)
    gfx.setColor(gfx.kColorBlack)

    -- Header
    gfx.fillRect(0, 0, 400, 22)
    gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
    gfx.drawText("*HEADLINE CRAPS*", 10, 3)
    gfx.drawTextAligned(tostring(#Craps.frozenPool) .. " IN SHOE", 390, 3, kTextAlignment.right)
    gfx.setImageDrawMode(gfx.kDrawModeCopy)

    if #Craps.frozenPool == 0 then
        gfx.drawTextAligned("*No unread stories in this shoe.*", 200, 108, kTextAlignment.center)
        gfx.drawTextAligned("[B] Back to Lobby", 200, 134, kTextAlignment.center)
        return
    end

    -- Left felt area with two bouncy dice
    local jitterX = (Craps.phase == "ROLLING") and math.random(-5, 5) or 0
    local jitterY = (Craps.phase == "ROLLING") and math.random(-6, 6) or 0
    drawDie(26 + jitterX, 62 + jitterY, 64, Craps.die1)
    drawDie(106 - jitterX, 74 - jitterY, 64, Craps.die2)

    -- Sum readout under dice
    local total = Craps.die1 + Craps.die2
    if Craps.phase == "LANDED" and Craps.result then
        local label
        if Craps.result.fellBack then
            label = tostring(total) .. " EMPTY -> WILDCARD!"
        elseif Craps.result.isWildcard then
            label = tostring(total) .. " - JACKPOT WILD!"
        else
            label = tostring(total) .. " - " .. string.upper(Craps.result.resolvedTopic)
        end
        gfx.fillRoundRect(12, 162, 174, 28, 3)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("*" .. label .. "*", 99, 168, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    elseif Craps.phase == "ROLLING" then
        gfx.drawTextAligned("*Rolling...*", 99, 168, kTextAlignment.center)
    else
        gfx.drawTextAligned("*Shake or press [A]*", 99, 168, kTextAlignment.center)
    end

    -- Right-side 2d6 odds table
    local tx = 200
    gfx.drawLine(tx - 6, 26, tx - 6, 214)
    local highlightTopic = nil
    if Craps.phase == "LANDED" and Craps.result then
        highlightTopic = Craps.result.isWildcard and "Wildcard" or Craps.result.resolvedTopic
    end

    for i = 1, #Logic.CRAPS_LEGEND do
        local row = Logic.CRAPS_LEGEND[i]
        local rowY = 30 + (i - 1) * 26
        local isHit = (highlightTopic == row.topic)
        local count = (row.topic == "Wildcard") and #Craps.frozenPool or #(Craps.byTopic[row.topic] or {})

        if isHit then
            gfx.fillRoundRect(tx - 2, rowY - 2, 194, 22, 2)
            gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        end
        gfx.drawText("*" .. row.rolls .. "*", tx + 4, rowY + 1)
        gfx.drawText(row.topic, tx + 52, rowY + 1)
        local countStr = (row.topic == "Wildcard") and "ANY" or tostring(count)
        gfx.drawTextAligned(countStr, 388, rowY + 1, kTextAlignment.right)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    end

    -- Footer (spatially matched: [B] left, [A] right)
    gfx.drawLine(0, 218, 400, 218)
    gfx.drawText("[B] Lobby", 10, 222)
    gfx.drawTextAligned("Shake / [A] Roll", 390, 222, kTextAlignment.right)
end

return Craps

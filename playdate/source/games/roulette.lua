-- News Roulette: screen-aligned 1-bit dithered slices (zero rotation shimmer),
-- 24 evenly spaced outer rim pegs, springy top flapper, and dt-scaled crank physics.

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"

local gfx <const> = playdate.graphics

Roulette = {}

-- Six unmistakable 8x8 1-bit patterns (stay fixed in screen space during spin!).
local TOPIC_PATTERNS <const> = {
    World    = { 0xEE, 0xDD, 0xBB, 0x77, 0xEE, 0xDD, 0xBB, 0x77 }, -- diagonal stripes
    Politics = { 0xCC, 0xCC, 0x33, 0x33, 0xCC, 0xCC, 0x33, 0x33 }, -- 2x2 checker
    Tech     = { 0xAA, 0x55, 0xAA, 0x55, 0xAA, 0x55, 0xAA, 0x55 }, -- fine halftone
    Business = { 0xFF, 0x00, 0xFF, 0xFF, 0xFF, 0x00, 0xFF, 0xFF }, -- horizontal pinstripe
    Science  = { 0xFF, 0xDF, 0xFF, 0xFD, 0xFF, 0xDF, 0xFF, 0xFD }, -- light sparse dots
    Local    = { 0xDB, 0xDB, 0xDB, 0xDB, 0xDB, 0xDB, 0xDB, 0xDB }, -- vertical stripes
}

local WHEEL_CX <const> = 114
local WHEEL_CY <const> = 128
local WHEEL_R <const> = 86
local PEG_COUNT <const> = 24
local PEG_STEP <const> = 360 / PEG_COUNT
local MIN_LAUNCH_VEL <const> = 140
local STOP_VEL <const> = 14

Roulette.angle = 0
Roulette.velocity = 0
Roulette.armed = false
Roulette.phase = "READY"    -- READY | SPINNING | LANDED
Roulette.landTimer = 0
Roulette.flapperDeflect = 0
Roulette.lastPegIndex = 0
Roulette.slices = {}
Roulette.frozenPool = {}
Roulette.wonTopic = nil
Roulette.lastKeptId = nil
Roulette.onPickStory = nil
Roulette.onExit = nil

function Roulette.refreshPool()
    local pool = Store.getActivePool()
    Roulette.frozenPool = {}
    for i = 1, #pool do
        Roulette.frozenPool[i] = pool[i]
    end
    local activeTopics = Logic.groupByTopic(Roulette.frozenPool)
    Roulette.slices = Logic.computeRouletteSlices(activeTopics, 28)
end

function Roulette.enter(onPickStory, onExit, lastKeptId)
    Roulette.onPickStory = onPickStory
    Roulette.onExit = onExit
    Roulette.lastKeptId = lastKeptId
    Roulette.velocity = 0
    Roulette.armed = false
    Roulette.phase = "READY"
    Roulette.landTimer = 0
    Roulette.flapperDeflect = 0
    Roulette.wonTopic = nil
    Roulette.refreshPool()
    Roulette.lastPegIndex = math.floor((Roulette.angle % 360) / PEG_STEP)
    -- Flush accumulated crank change from Lobby/Reader so entering never triggers a phantom spin.
    playdate.getCrankChange()
end

function Roulette.exit()
    Roulette.velocity = 0
    Roulette.armed = false
    Roulette.phase = "READY"
end

function Roulette.isBusy()
    return Roulette.phase == "SPINNING" or Roulette.phase == "LANDED"
end

function Roulette.update(dt)
    local clampedDt = math.min(dt, 0.05)

    -- Decay visual flapper deflection.
    if Roulette.flapperDeflect ~= 0 then
        Roulette.flapperDeflect = Roulette.flapperDeflect * (0.72 ^ (clampedDt * 60))
        if math.abs(Roulette.flapperDeflect) < 0.4 then
            Roulette.flapperDeflect = 0
        end
    end

    if #Roulette.slices == 0 then
        if playdate.buttonJustPressed(playdate.kButtonB) and Roulette.onExit then
            Audio.uiBlip()
            Roulette.onExit()
        end
        return
    end

    if Roulette.phase == "LANDED" then
        Roulette.landTimer = Roulette.landTimer - clampedDt
        if Roulette.landTimer <= 0 then
            local story = Store.pickRandomStoryFromTopic(Roulette.frozenPool, Roulette.wonTopic, Roulette.lastKeptId)
            Roulette.phase = "READY"
            Roulette.armed = false
            Roulette.velocity = 0
            if story and Roulette.onPickStory then
                Roulette.onPickStory(story)
            elseif Roulette.onExit then
                Roulette.onExit()
            end
        end
        return
    end

    -- Back to Lobby when not spinning.
    if Roulette.phase == "READY" and playdate.buttonJustPressed(playdate.kButtonB) then
        Audio.uiBlip()
        if Roulette.onExit then
            Roulette.onExit()
        end
        return
    end

    -- Crank input imparts angular velocity (works in either direction).
    local crankDelta = playdate.getCrankChange()
    if math.abs(crankDelta) > 0.5 then
        local impulse = crankDelta * 22
        Roulette.velocity = math.max(-1100, math.min(1100, Roulette.velocity * 0.55 + impulse))
        if math.abs(Roulette.velocity) >= MIN_LAUNCH_VEL then
            Roulette.armed = true
            Roulette.phase = "SPINNING"
        end
    end

    -- A-button fallback spin when crank is docked (wide range covers full 360-degree wheel).
    if Roulette.phase == "READY" and playdate.buttonJustPressed(playdate.kButtonA) then
        Roulette.velocity = 480 + math.random(0, 580)
        Roulette.armed = true
        Roulette.phase = "SPINNING"
    end

    -- Advance wheel rotation and detect peg crossings along swept angle.
    if math.abs(Roulette.velocity) > 0.1 then
        Roulette.angle = (Roulette.angle + Roulette.velocity * clampedDt) % 360
        if Roulette.angle < 0 then
            Roulette.angle = Roulette.angle + 360
        end

        local curPeg = math.floor(Roulette.angle / PEG_STEP)
        if curPeg ~= Roulette.lastPegIndex then
            Roulette.lastPegIndex = curPeg
            Roulette.flapperDeflect = (Roulette.velocity >= 0) and -9 or 9
            local pitch = 740 + math.min(400, math.abs(Roulette.velocity) * 0.35)
            Audio.pegTick(pitch)
        end

        -- Frame-rate-independent exponential friction decay.
        Roulette.velocity = Roulette.velocity * (0.974 ^ (clampedDt * 60))
    end

    -- Keep landing check outside the velocity > 0.1 guard so counter-cranking to 0 always lands.
    if Roulette.armed and math.abs(Roulette.velocity) < STOP_VEL then
        Roulette.velocity = 0
        local sl = Logic.sliceAtPointer(Roulette.slices, Roulette.angle)
        Roulette.wonTopic = sl and sl.topic or nil
        Roulette.phase = "LANDED"
        Roulette.landTimer = 0.55
        Audio.winChime()
    elseif not Roulette.armed and math.abs(Roulette.velocity) < 5 then
        Roulette.velocity = 0
    end
end

function Roulette.draw()
    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(0, 0, 400, 240)
    gfx.setColor(gfx.kColorBlack)

    -- Header bar
    gfx.fillRect(0, 0, 400, 22)
    gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
    gfx.drawText("*NEWS ROULETTE*", 10, 3)
    gfx.drawTextAligned(tostring(#Roulette.frozenPool) .. " IN SHOE", 390, 3, kTextAlignment.right)
    gfx.setImageDrawMode(gfx.kDrawModeCopy)

    if #Roulette.slices == 0 then
        gfx.drawTextAligned("*No unread stories in this shoe.*", 200, 108, kTextAlignment.center)
        gfx.drawTextAligned("[B] Back to Lobby", 200, 134, kTextAlignment.center)
        return
    end

    local rx = WHEEL_CX - WHEEL_R
    local ry = WHEEL_CY - WHEEL_R
    local diam = WHEEL_R * 2

    -- Outer rim
    gfx.setLineWidth(2)
    gfx.drawCircleAtPoint(WHEEL_CX, WHEEL_CY, WHEEL_R + 3)

    -- Draw screen-aligned dithered slices (zero rotation shimmer!)
    for i = 1, #Roulette.slices do
        local sl = Roulette.slices[i]
        local sDeg = sl.startAngle + Roulette.angle
        local eDeg = sl.endAngle + Roulette.angle
        local pat = TOPIC_PATTERNS[sl.topic] or TOPIC_PATTERNS.World
        gfx.setPattern(pat)
        gfx.fillEllipseInRect(rx, ry, diam, diam, sDeg, eDeg)
    end
    gfx.setColor(gfx.kColorBlack)

    -- Draw crisp spoke dividers
    if #Roulette.slices > 1 then
        gfx.setLineWidth(2)
        for i = 1, #Roulette.slices do
            local rad = math.rad(Roulette.slices[i].startAngle + Roulette.angle - 90)
            local x2 = WHEEL_CX + math.cos(rad) * WHEEL_R
            local y2 = WHEEL_CY + math.sin(rad) * WHEEL_R
            gfx.drawLine(WHEEL_CX, WHEEL_CY, x2, y2)
        end
    end
    gfx.setLineWidth(1)
    gfx.drawCircleAtPoint(WHEEL_CX, WHEEL_CY, WHEEL_R)

    -- 24 evenly spaced outer rim pegs
    for p = 0, PEG_COUNT - 1 do
        local rad = math.rad(p * PEG_STEP + Roulette.angle - 90)
        local px = WHEEL_CX + math.cos(rad) * (WHEEL_R - 4)
        local py = WHEEL_CY + math.sin(rad) * (WHEEL_R - 4)
        gfx.setColor(gfx.kColorWhite)
        gfx.fillCircleAtPoint(px, py, 3)
        gfx.setColor(gfx.kColorBlack)
        gfx.fillCircleAtPoint(px, py, 2)
    end

    -- Center hub
    gfx.setColor(gfx.kColorWhite)
    gfx.fillCircleAtPoint(WHEEL_CX, WHEEL_CY, 16)
    gfx.setColor(gfx.kColorBlack)
    gfx.setLineWidth(2)
    gfx.drawCircleAtPoint(WHEEL_CX, WHEEL_CY, 16)
    gfx.fillCircleAtPoint(WHEEL_CX, WHEEL_CY, 5)
    gfx.setLineWidth(1)

    -- Springy top flapper pointer at 12 o'clock
    local tipX = WHEEL_CX + Roulette.flapperDeflect
    local tipY = WHEEL_CY - WHEEL_R + 10
    gfx.setColor(gfx.kColorWhite)
    gfx.fillTriangle(WHEEL_CX - 8, 25, WHEEL_CX + 8, 25, tipX, tipY + 2)
    gfx.setColor(gfx.kColorBlack)
    gfx.fillTriangle(WHEEL_CX - 6, 26, WHEEL_CX + 6, 26, tipX, tipY)

    -- Right-side topic legend highlighting whichever slice sits under the pointer
    local activeSlice = Logic.sliceAtPointer(Roulette.slices, Roulette.angle)
    local lx = 220
    local ly = 32
    gfx.drawLine(lx - 8, 26, lx - 8, 214)

    for i = 1, #Roulette.slices do
        local sl = Roulette.slices[i]
        local isCurrent = (activeSlice and activeSlice.topic == sl.topic)
        local rowY = ly + (i - 1) * 26
        if isCurrent then
            gfx.setColor(gfx.kColorBlack)
            gfx.fillRoundRect(lx - 2, rowY - 2, 174, 22, 2)
        end

        -- Pattern swatch box
        gfx.setColor(gfx.kColorWhite)
        gfx.fillRect(lx + 2, rowY + 2, 14, 14)
        local pat = TOPIC_PATTERNS[sl.topic] or TOPIC_PATTERNS.World
        gfx.setPattern(pat)
        gfx.fillRect(lx + 3, rowY + 3, 12, 12)
        gfx.setColor(gfx.kColorBlack)
        gfx.drawRect(lx + 2, rowY + 2, 14, 14)

        if isCurrent then
            gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        end
        gfx.drawText("*" .. sl.topic .. "*", lx + 22, rowY + 1)
        gfx.drawTextAligned(tostring(sl.count), 388, rowY + 1, kTextAlignment.right)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    end

    -- Status / prompt footer
    gfx.drawLine(0, 218, 400, 218)
    if Roulette.phase == "LANDED" and Roulette.wonTopic then
        gfx.fillRect(0, 218, 400, 22)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("WINNER: " .. string.upper(Roulette.wonTopic) .. "!", 200, 221, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    else
        gfx.drawText("[B] Lobby", 10, 222)
        gfx.drawTextAligned("Crank / [A] Spin", 390, 222, kTextAlignment.right)
    end
end

return Roulette

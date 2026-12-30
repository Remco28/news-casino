-- Headline Slots: crank-pull one-armed bandit with 3 reels and 6 custom 1-bit topic icons.
-- 3-of-a-kind or 2-of-a-kind deals from the matched topic; 3 distinct topics let the player pick!

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"

local gfx <const> = playdate.graphics

Slots = {}

Slots.phase = "READY"      -- READY | SPINNING | PICK | LANDED
Slots.reelTopics = { "World", "Tech", "Science" }
Slots.targetTopics = { "World", "Tech", "Science" }
Slots.reelLocked = { true, true, true }
Slots.reelTimers = { 0, 0, 0 }
Slots.spinTick = 0
Slots.leverPull = 0        -- 0..1 visual pull angle
Slots.landTimer = 0
Slots.outcome = nil
Slots.selectedReel = 2
Slots.frozenPool = {}
Slots.activeTopicList = {}
Slots.lastKeptId = nil
Slots.onPickStory = nil
Slots.onExit = nil

local icons = nil

-- Procedurally render crisp 32x32 1-bit monochrome icons for all 6 topics.
local function buildIcons()
    if icons then
        return
    end
    icons = {}

    local function makeIcon(drawFn)
        local img = gfx.image.new(32, 32, gfx.kColorWhite)
        gfx.pushContext(img)
        gfx.setColor(gfx.kColorBlack)
        gfx.setLineWidth(2)
        drawFn()
        gfx.setLineWidth(1)
        gfx.popContext()
        return img
    end

    -- World: Globe with equator and meridians
    icons.World = makeIcon(function()
        gfx.drawCircleAtPoint(16, 16, 12)
        gfx.drawLine(4, 16, 28, 16)
        gfx.drawLine(16, 4, 16, 28)
        gfx.drawEllipseInRect(10, 4, 12, 24)
    end)

    -- Business: Rising bar chart
    icons.Business = makeIcon(function()
        gfx.drawLine(4, 27, 28, 27)
        gfx.fillRect(6, 18, 5, 9)
        gfx.fillRect(14, 12, 5, 15)
        gfx.fillRect(22, 6, 5, 21)
    end)

    -- Tech: Microchip with pins
    icons.Tech = makeIcon(function()
        gfx.drawRect(9, 9, 14, 14)
        gfx.fillRect(13, 13, 6, 6)
        for offset = 11, 21, 5 do
            gfx.drawLine(offset, 4, offset, 9)
            gfx.drawLine(offset, 23, offset, 28)
            gfx.drawLine(4, offset, 9, offset)
            gfx.drawLine(23, offset, 28, offset)
        end
    end)

    -- Science: Erlenmeyer flask
    icons.Science = makeIcon(function()
        gfx.drawLine(12, 5, 20, 5)
        gfx.drawLine(14, 5, 14, 12)
        gfx.drawLine(18, 5, 18, 12)
        gfx.drawLine(14, 12, 6, 26)
        gfx.drawLine(18, 12, 26, 26)
        gfx.drawLine(6, 26, 26, 26)
        gfx.fillTriangle(9, 25, 23, 25, 16, 18)
    end)

    -- Politics: Capitol dome and columns
    icons.Politics = makeIcon(function()
        gfx.drawLine(16, 4, 16, 8)
        gfx.drawArc(16, 15, 7, 270, 90)
        gfx.drawLine(7, 15, 25, 15)
        gfx.drawLine(9, 15, 9, 25)
        gfx.drawLine(14, 15, 14, 25)
        gfx.drawLine(18, 15, 18, 25)
        gfx.drawLine(23, 15, 23, 25)
        gfx.fillRect(5, 25, 22, 3)
    end)

    -- Local: NY Metro / NJ skyline & location pin
    icons.Local = makeIcon(function()
        gfx.fillRect(5, 15, 6, 12)
        gfx.fillRect(13, 8, 6, 19)
        gfx.drawLine(16, 4, 16, 8)
        gfx.fillRect(21, 13, 6, 14)
        gfx.drawLine(3, 27, 29, 27)
        gfx.setColor(gfx.kColorWhite)
        gfx.fillRect(7, 18, 2, 2)
        gfx.fillRect(15, 11, 2, 2)
        gfx.fillRect(15, 16, 2, 2)
        gfx.fillRect(23, 16, 2, 2)
        gfx.setColor(gfx.kColorBlack)
    end)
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
        for r = 1, 3 do
            Slots.reelTopics[r] = Slots.activeTopicList[((r - 1) % #Slots.activeTopicList) + 1]
        end
    end
end

function Slots.enter(onPickStory, onExit, lastKeptId)
    buildIcons()
    Slots.onPickStory = onPickStory
    Slots.onExit = onExit
    Slots.lastKeptId = lastKeptId
    Slots.phase = "READY"
    Slots.leverPull = 0
    Slots.outcome = nil
    Slots.selectedReel = 2
    Slots.refreshPool()
    -- Flush accumulated crank change from previous scene.
    playdate.getCrankChange()
end

function Slots.exit()
    Slots.phase = "READY"
    Slots.leverPull = 0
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

local function launchSpin()
    if #Slots.activeTopicList == 0 or Slots.phase ~= "READY" then
        return
    end
    for r = 1, 3 do
        Slots.targetTopics[r] = randomActiveTopic()
        Slots.reelLocked[r] = false
    end
    Slots.reelTimers = { 0.60, 1.05, 1.50 }
    Slots.spinTick = 0
    Slots.leverPull = 1.0
    Slots.outcome = nil
    Slots.phase = "SPINNING"
    Audio.pegTick(520)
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

function Slots.update(dt)
    local clampedDt = math.min(dt, 0.05)

    -- Spring lever back upright smoothly.
    if Slots.leverPull > 0 and Slots.phase ~= "READY" then
        Slots.leverPull = math.max(0, Slots.leverPull - clampedDt * 2.8)
    end

    if #Slots.activeTopicList == 0 then
        if playdate.buttonJustPressed(playdate.kButtonB) and Slots.onExit then
            Audio.uiBlip()
            Slots.onExit()
        end
        return
    end

    if Slots.phase == "SPINNING" then
        Slots.spinTick = Slots.spinTick + clampedDt
        local tickStep = Slots.spinTick >= 0.065
        if tickStep then
            Slots.spinTick = 0
        end

        local allLocked = true
        for r = 1, 3 do
            if not Slots.reelLocked[r] then
                Slots.reelTimers[r] = Slots.reelTimers[r] - clampedDt
                if Slots.reelTimers[r] <= 0 then
                    Slots.reelLocked[r] = true
                    Slots.reelTopics[r] = Slots.targetTopics[r]
                    Audio.reelLock(r)
                else
                    allLocked = false
                    if tickStep then
                        Slots.reelTopics[r] = randomActiveTopic()
                        Audio.pegTick(760 + r * 60)
                    end
                end
            end
        end

        if allLocked then
            Slots.outcome = Logic.resolveSlotsOutcome(
                Slots.reelTopics[1],
                Slots.reelTopics[2],
                Slots.reelTopics[3]
            )
            if Slots.outcome.kind == "pick" then
                Slots.phase = "PICK"
                Slots.selectedReel = 2
                Audio.uiBlip()
            else
                Slots.phase = "LANDED"
                Slots.landTimer = 0.65
                Audio.winChime()
            end
        end
        return
    end

    if Slots.phase == "LANDED" then
        Slots.landTimer = Slots.landTimer - clampedDt
        if Slots.landTimer <= 0 then
            openTopicStory(Slots.outcome and Slots.outcome.topic or nil)
        end
        return
    end

    if Slots.phase == "PICK" then
        if playdate.buttonJustPressed(playdate.kButtonLeft) then
            Slots.selectedReel = 1
            Audio.uiBlip()
        elseif playdate.buttonJustPressed(playdate.kButtonUp) then
            Slots.selectedReel = 2
            Audio.uiBlip()
        elseif playdate.buttonJustPressed(playdate.kButtonRight) then
            Slots.selectedReel = 3
            Audio.uiBlip()
        elseif playdate.buttonJustPressed(playdate.kButtonA) then
            Audio.winChime()
            openTopicStory(Slots.reelTopics[Slots.selectedReel])
        elseif playdate.buttonJustPressed(playdate.kButtonB) then
            -- Re-arm slots if player wants to spin again instead of picking.
            Slots.phase = "READY"
            Slots.refreshPool()
            playdate.getCrankChange()
            Audio.uiBlip()
        end
        return
    end

    -- READY phase
    if playdate.buttonJustPressed(playdate.kButtonB) then
        Audio.uiBlip()
        if Slots.onExit then
            Slots.onExit()
        end
        return
    end

    if playdate.buttonJustPressed(playdate.kButtonA) then
        launchSpin()
        return
    end

    -- Pull crank down like a one-armed bandit lever!
    local crankDelta = playdate.getCrankChange()
    if crankDelta > 1.5 then
        Slots.leverPull = math.min(1.0, Slots.leverPull + crankDelta / 90.0)
        if Slots.leverPull >= 0.85 then
            launchSpin()
        end
    elseif Slots.leverPull > 0 then
        Slots.leverPull = math.max(0, Slots.leverPull - clampedDt * 2.2)
    end
end

function Slots.draw()
    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(0, 0, 400, 240)
    gfx.setColor(gfx.kColorBlack)

    -- Header
    gfx.fillRect(0, 0, 400, 22)
    gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
    gfx.drawText("*HEADLINE SLOTS*", 10, 3)
    gfx.drawTextAligned(tostring(#Slots.frozenPool) .. " IN SHOE", 390, 3, kTextAlignment.right)
    gfx.setImageDrawMode(gfx.kDrawModeCopy)

    if #Slots.activeTopicList == 0 then
        gfx.drawTextAligned("*No unread stories in this shoe.*", 200, 108, kTextAlignment.center)
        gfx.drawTextAligned("[B] Back to Lobby", 200, 134, kTextAlignment.center)
        return
    end

    -- Machine cabinet frame
    gfx.setLineWidth(2)
    gfx.drawRoundRect(14, 34, 326, 138, 6)
    gfx.setLineWidth(1)

    -- Three reel windows
    local reelW = 94
    local reelH = 112
    local reelY = 47
    for r = 1, 3 do
        local rx = 24 + (r - 1) * 106
        local topic = Slots.reelTopics[r]
        local isSelected = (Slots.phase == "PICK" and Slots.selectedReel == r)
        local isWinner = (Slots.phase == "LANDED" and Slots.outcome and Slots.outcome.topic == topic)

        if isSelected or isWinner then
            gfx.setLineWidth(3)
            gfx.drawRoundRect(rx - 2, reelY - 2, reelW + 4, reelH + 4, 4)
            gfx.setLineWidth(1)
        else
            gfx.drawRoundRect(rx, reelY, reelW, reelH, 3)
        end

        -- Subtle top/bottom roller shading lines
        gfx.drawLine(rx + 4, reelY + 8, rx + reelW - 4, reelY + 8)
        gfx.drawLine(rx + 4, reelY + reelH - 8, rx + reelW - 4, reelY + reelH - 8)

        local jitter = (not Slots.reelLocked[r]) and math.random(-5, 5) or 0
        local icon = icons and icons[topic]
        if icon then
            icon:draw(rx + math.floor((reelW - 32) / 2), reelY + 24 + jitter)
        end

        local short = Logic.TOPIC_SHORT[topic] or string.upper(topic:sub(1, 3))
        gfx.drawTextAligned("*" .. short .. "*", rx + math.floor(reelW / 2), reelY + 68 + math.floor(jitter / 2), kTextAlignment.center)
        gfx.drawTextAligned(topic, rx + math.floor(reelW / 2), reelY + 86, kTextAlignment.center)
    end

    -- Right-side tactile crank lever
    local pivotX, pivotY = 362, 134
    gfx.fillRect(340, 122, 14, 24)
    gfx.fillCircleAtPoint(pivotX, pivotY, 6)
    -- Lever travels from top (y=54) down to y=172 as leverPull goes 0..1
    local knobY = math.floor(54 + Slots.leverPull * 114)
    local knobX = 374
    gfx.setLineWidth(3)
    gfx.drawLine(pivotX, pivotY, knobX, knobY)
    gfx.setLineWidth(1)
    gfx.fillCircleAtPoint(knobX, knobY, 9)
    gfx.setColor(gfx.kColorWhite)
    gfx.fillCircleAtPoint(knobX - 3, knobY - 3, 2)
    gfx.setColor(gfx.kColorBlack)

    -- Status banner below cabinet
    if Slots.phase == "LANDED" and Slots.outcome then
        local banner = (Slots.outcome.kind == "jackpot")
            and ("JACKPOT! " .. string.upper(Slots.outcome.topic))
            or ("MATCH! " .. string.upper(Slots.outcome.topic))
        gfx.fillRoundRect(14, 180, 326, 28, 3)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("*" .. banner .. "*", 177, 186, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    elseif Slots.phase == "PICK" then
        gfx.fillRoundRect(14, 180, 326, 28, 3)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("*[< ^ >] Pick Reel · [A] Read*", 177, 186, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    elseif Slots.phase == "SPINNING" then
        gfx.drawTextAligned("*Reels spinning...*", 177, 186, kTextAlignment.center)
    else
        gfx.drawTextAligned("*Pull Crank down or press [A]*", 177, 186, kTextAlignment.center)
    end

    -- Footer (spatially matched: [B] left, [A] right)
    gfx.drawLine(0, 218, 400, 218)
    gfx.drawText("[B] Lobby", 10, 222)
    gfx.drawTextAligned("Crank Pull / [A] Spin", 390, 222, kTextAlignment.right)
end

return Slots

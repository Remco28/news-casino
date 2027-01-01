-- News Casino — Panic Playdate Entry Point, Lobby, Scene Manager & Lifecycle Hooks

import "CoreLibs/graphics"
import "CoreLibs/timer"
import "CoreLibs/qrcode"

import "logic"
import "store"
import "sync"
import "audio"
import "qrcode"
import "reader"
import "games/roulette"
import "games/craps"
import "games/slots"

local gfx <const> = playdate.graphics

local GAMES <const> = {
    { id = "roulette", name = "News Roulette",  desc = "Crank the 6-topic wheel" },
    { id = "craps",    name = "Headline Craps", desc = "Shake 2d6 bell-curve dice" },
    { id = "slots",    name = "Headline Slots", desc = "Pull lever · 3 topic reels" },
}

local scene = "LOBBY"        -- LOBBY | ROULETTE | CRAPS | SLOTS | READER
local returnGame = "ROULETTE"
local selectedGameIdx = 1
local lastKeptId = nil
local lastFrameMs = 0
local toastMsg = nil
local toastUntilMs = 0

local function showToast(msg, durationMs)
    toastMsg = msg
    toastUntilMs = playdate.getCurrentTimeMilliseconds() + (durationMs or 1800)
end

local function enterLobby()
    if scene == "ROULETTE" then
        Roulette.exit()
    elseif scene == "CRAPS" then
        Craps.exit()
    elseif scene == "SLOTS" then
        Slots.exit()
    elseif scene == "READER" then
        Reader.close()
    end

    scene = "LOBBY"
    if Store.hasPendingEdition() then
        local _, needsFollowupRefresh = Store.applyPendingEdition()
        showToast("Edition updated!", 1600)
        if needsFollowupRefresh and Sync.state == "IDLE" then
            Sync.request(false)
        end
    else
        Store.rebuildPools()
    end
end

local function openStoryReader(story, fromScene)
    returnGame = fromScene
    if fromScene == "ROULETTE" then
        Roulette.exit()
    elseif fromScene == "CRAPS" then
        Craps.exit()
    elseif fromScene == "SLOTS" then
        Slots.exit()
    end

    scene = "READER"
    Reader.open(story, function(action, finishedStory)
        if action == "keep" then
            lastKeptId = finishedStory.id
        else
            lastKeptId = nil
        end

        -- If active shoe is now empty, celebrate in Lobby!
        if #Store.getActivePool() == 0 then
            enterLobby()
            return
        end

        -- Otherwise return directly to the active casino game.
        if returnGame == "ROULETTE" then
            scene = "ROULETTE"
            Roulette.enter(function(s) openStoryReader(s, "ROULETTE") end, enterLobby, lastKeptId)
        elseif returnGame == "CRAPS" then
            scene = "CRAPS"
            Craps.enter(function(s) openStoryReader(s, "CRAPS") end, enterLobby, lastKeptId)
        elseif returnGame == "SLOTS" then
            scene = "SLOTS"
            Slots.enter(function(s) openStoryReader(s, "SLOTS") end, enterLobby, lastKeptId)
        else
            enterLobby()
        end
    end)
end

local function launchSelectedGame()
    if #Store.getActivePool() == 0 then
        return
    end
    local g = GAMES[selectedGameIdx]
    Audio.uiBlip()
    if g.id == "roulette" then
        scene = "ROULETTE"
        Roulette.enter(function(s) openStoryReader(s, "ROULETTE") end, enterLobby, lastKeptId)
    elseif g.id == "craps" then
        scene = "CRAPS"
        Craps.enter(function(s) openStoryReader(s, "CRAPS") end, enterLobby, lastKeptId)
    elseif g.id == "slots" then
        scene = "SLOTS"
        Slots.enter(function(s) openStoryReader(s, "SLOTS") end, enterLobby, lastKeptId)
    end
end

local function setupSystemMenu()
    local menu = playdate.getSystemMenu()
    menu:addMenuItem("Sync Now", function()
        -- Safe: Sync.request() only flags state; actual HTTPS runs from playdate.update().
        if Sync.request(true) then
            showToast("Sync requested", 1400)
        elseif Sync.isActive() then
            showToast("Sync already active", 1400)
        else
            showToast(Sync.statusText ~= "" and Sync.statusText or "Sync unavailable", 1400)
        end
    end)
    menu:addMenuItem("Undo last Done", function()
        if Store.undoLastDismiss() then
            showToast("Story restored", 1600)
            if scene == "ROULETTE" and not Roulette.isBusy() then
                Roulette.refreshPool()
            elseif scene == "CRAPS" and not Craps.isBusy() then
                Craps.refreshPool()
            elseif scene == "SLOTS" and not Slots.isBusy() then
                Slots.refreshPool()
            end
        else
            showToast("Nothing to undo", 1400)
        end
    end)
    menu:addMenuItem("Load Demo Wire", function()
        if Store.loadDemoEdition() then
            enterLobby()
            showToast("Demo edition loaded", 1800)
        else
            showToast("No demo bundled", 1500)
        end
    end)
end

local function updateLobby()
    if Store.hasPendingEdition() then
        local _, needsFollowupRefresh = Store.applyPendingEdition()
        showToast("New wire synced!", 1600)
        -- Only re-sync immediately when a deferred download aged past cooldown under a plausible clock.
        if needsFollowupRefresh and Sync.state == "IDLE" then
            Sync.request(false)
        end
    end

    local dailyCount = Store.getDailyCount()
    local backCount = Store.getBackCount()

    -- Toggle between Daily Shoe and Back Issues with Left / Right.
    if backCount > 0 or Store.getShoeMode() == "back" then
        if playdate.buttonJustPressed(playdate.kButtonLeft) and Store.getShoeMode() ~= "daily" then
            Store.setShoeMode("daily")
            Audio.uiBlip()
        elseif playdate.buttonJustPressed(playdate.kButtonRight) and backCount > 0 and Store.getShoeMode() ~= "back" then
            Store.setShoeMode("back")
            Audio.uiBlip()
        end
    end

    local activePool = Store.getActivePool()
    if #activePool == 0 then
        if playdate.buttonJustPressed(playdate.kButtonA) then
            if Store.getShoeMode() == "daily" and backCount > 0 then
                Store.setShoeMode("back")
                Audio.uiBlip()
            elseif Store.getShoeMode() == "back" and dailyCount > 0 then
                Store.setShoeMode("daily")
                Audio.uiBlip()
            else
                Sync.request(true)
                Audio.uiBlip()
            end
        elseif not Store.hasEdition() and playdate.buttonJustPressed(playdate.kButtonB) then
            if Store.loadDemoEdition() then
                Audio.winChime()
                showToast("Demo wire loaded!", 1600)
            else
                showToast("No demo bundled", 1500)
            end
        end
        return
    end

    if playdate.buttonJustPressed(playdate.kButtonUp) then
        selectedGameIdx = selectedGameIdx - 1
        if selectedGameIdx < 1 then selectedGameIdx = #GAMES end
        Audio.uiBlip()
    elseif playdate.buttonJustPressed(playdate.kButtonDown) then
        selectedGameIdx = selectedGameIdx + 1
        if selectedGameIdx > #GAMES then selectedGameIdx = 1 end
        Audio.uiBlip()
    elseif playdate.buttonJustPressed(playdate.kButtonA) then
        launchSelectedGame()
    end
end

local function drawLobby()
    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(0, 0, 400, 240)
    gfx.setColor(gfx.kColorBlack)

    -- Inverted top casino marquee
    gfx.fillRect(0, 0, 400, 26)
    gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
    gfx.drawText("*NEWS CASINO*", 12, 5)
    local badge = Sync.statusText
    local stale = Store.getEditionAgeText()
    local isNominalBadge = (badge == nil or badge == "" or badge == "Cached" or badge == "Synced")
    if Store.isDemo and isNominalBadge and not Sync.isActive() then
        badge = "Demo"
    elseif stale and isNominalBadge and not Sync.isActive() then
        badge = stale
    end
    if badge and #badge > 0 then
        gfx.drawTextAligned(badge, 388, 5, kTextAlignment.right)
    end
    gfx.setImageDrawMode(gfx.kDrawModeCopy)

    -- Shoe selector bar (Daily Shoe vs Back Issues)
    local dailyCount = Store.getDailyCount()
    local backCount = Store.getBackCount()
    local mode = Store.getShoeMode()
    local activePool = Store.getActivePool()

    gfx.drawLine(0, 52, 400, 52)
    if mode == "daily" then
        gfx.fillRoundRect(10, 31, 184, 18, 2)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("*DAILY SHOE (" .. dailyCount .. ")*", 102, 33, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
        gfx.drawTextAligned("Back Issues (" .. backCount .. ")", 298, 33, kTextAlignment.center)
    else
        gfx.drawTextAligned("Daily Shoe (" .. dailyCount .. ")", 102, 33, kTextAlignment.center)
        gfx.fillRoundRect(206, 31, 184, 18, 2)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("*BACK ISSUES (" .. backCount .. ")*", 298, 33, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    end

    -- Empty state screens (spatially matched: [B] left, [A] right)
    if not Store.hasEdition() then
        gfx.drawTextAligned("*NO EDITION YET*", 200, 80, kTextAlignment.center)
        gfx.drawTextInRect(
            "Press [B] to play the bundled Demo Wire, or [A] to sync the live wire over Wi-Fi.",
            32, 106, 336, 48, nil, nil, kTextAlignment.center
        )
        gfx.drawRoundRect(34, 166, 156, 28, 3)
        gfx.drawTextAligned("*[B] Load Demo*", 112, 173, kTextAlignment.center)

        gfx.fillRoundRect(210, 166, 156, 28, 3)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("*[A] Sync Now*", 288, 173, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
        return
    end

    if #activePool == 0 then
        gfx.drawTextAligned("*TABLE'S CLOSED*", 200, 84, kTextAlignment.center)
        if mode == "daily" and backCount > 0 then
            gfx.drawTextAligned("Today's edition is complete.", 200, 110, kTextAlignment.center)
            gfx.fillRoundRect(92, 144, 216, 26, 3)
            gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
            gfx.drawTextAligned("*[A] Play Back Issues (" .. backCount .. ")*", 200, 150, kTextAlignment.center)
            gfx.setImageDrawMode(gfx.kDrawModeCopy)
        elseif mode == "back" and dailyCount > 0 then
            gfx.drawTextAligned("Back issues are complete.", 200, 110, kTextAlignment.center)
            gfx.fillRoundRect(92, 144, 216, 26, 3)
            gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
            gfx.drawTextAligned("*[A] Play Daily Shoe (" .. dailyCount .. ")*", 200, 150, kTextAlignment.center)
            gfx.setImageDrawMode(gfx.kDrawModeCopy)
        else
            gfx.drawTextAligned("You're all caught up. See you tomorrow.", 200, 110, kTextAlignment.center)
            gfx.fillRoundRect(126, 148, 148, 26, 3)
            gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
            gfx.drawTextAligned("*[A] Sync Now*", 200, 154, kTextAlignment.center)
            gfx.setImageDrawMode(gfx.kDrawModeCopy)
        end
        return
    end

    -- 3-game selector cards
    for i = 1, #GAMES do
        local g = GAMES[i]
        local y = 62 + (i - 1) * 50
        local selected = (i == selectedGameIdx)
        if selected then
            gfx.fillRoundRect(14, y, 372, 42, 3)
            gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
            gfx.drawText("*" .. g.name .. "*", 28, y + 6)
            gfx.drawText(g.desc, 28, y + 23)
            gfx.drawTextAligned("*PLAY >*", 374, y + 13, kTextAlignment.right)
            gfx.setImageDrawMode(gfx.kDrawModeCopy)
        else
            gfx.drawRoundRect(14, y, 372, 42, 3)
            gfx.drawText("*" .. g.name .. "*", 28, y + 6)
            gfx.drawText(g.desc, 28, y + 23)
        end
    end

    -- Footer controls (D-pad left, A right)
    gfx.drawLine(0, 218, 400, 218)
    if backCount > 0 then
        gfx.drawText("[Up/Dn] Game  [</>] Shoe", 10, 222)
    else
        gfx.drawText("[Up/Dn] Select Game", 10, 222)
    end
    gfx.drawTextAligned("*[A]* Play", 390, 222, kTextAlignment.right)
end

-- Boot initialization
local function initApp()
    math.randomseed(playdate.getSecondsSinceEpoch())
    playdate.display.setRefreshRate(30)
    Audio.init()
    Store.init()
    setupSystemMenu()
    lastFrameMs = playdate.getCurrentTimeMilliseconds()

    -- Kick off non-blocking launch sync (respects 4h cooldown automatically).
    Sync.request(false)
end

initApp()

function playdate.update()
    local nowMs = playdate.getCurrentTimeMilliseconds()
    local dt = math.max(0.001, (nowMs - lastFrameMs) / 1000.0)
    lastFrameMs = nowMs

    -- Required every frame for CoreLibs/qrcode and Audio win chimes.
    playdate.timer.updateTimers()

    -- Advance networking state machine from update() (safe for OS permission coroutine yield).
    local canDecodeNow = (scene == "LOBBY")
    Sync.update(canDecodeNow)

    if scene == "LOBBY" then
        updateLobby()
        drawLobby()
    elseif scene == "ROULETTE" then
        Roulette.update(dt)
        Roulette.draw()
    elseif scene == "CRAPS" then
        Craps.update(dt)
        Craps.draw()
    elseif scene == "SLOTS" then
        Slots.update(dt)
        Slots.draw()
    elseif scene == "READER" then
        Reader.update(dt)
        Reader.draw()
    end

    -- Transient toast overlay
    if toastMsg and nowMs < toastUntilMs then
        local tw = gfx.getTextSize("*" .. toastMsg .. "*") + 24
        local tx = math.floor((400 - tw) / 2)
        gfx.setColor(gfx.kColorWhite)
        gfx.fillRoundRect(tx - 2, 192, tw + 4, 24, 3)
        gfx.setColor(gfx.kColorBlack)
        gfx.fillRoundRect(tx, 194, tw, 20, 2)
        gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
        gfx.drawTextAligned("*" .. toastMsg .. "*", 200, 196, kTextAlignment.center)
        gfx.setImageDrawMode(gfx.kDrawModeCopy)
    else
        toastMsg = nil
    end
end

-- Lifecycle hooks (lock button fires deviceWillLock; low battery fires deviceWillSleep).
function playdate.deviceWillLock()
    Sync.onLock()
    if scene == "CRAPS" then
        Craps.onLock()
    end
    if not Store.isDemo then
        Store.saveMeta()
    end
end

function playdate.deviceDidUnlock()
    lastFrameMs = playdate.getCurrentTimeMilliseconds()
    Store.rebuildPools()

    if scene == "ROULETTE" then
        if not Roulette.isBusy() then
            Roulette.refreshPool()
            if #Store.getActivePool() == 0 then enterLobby() end
        end
    elseif scene == "CRAPS" then
        if not Craps.isBusy() then
            Craps.refreshPool()
            if #Store.getActivePool() == 0 then
                enterLobby()
            else
                Craps.onUnlock()
            end
        end
    elseif scene == "SLOTS" then
        if not Slots.isBusy() then
            Slots.refreshPool()
            if #Store.getActivePool() == 0 then enterLobby() end
        end
    end

    -- Check 4-hour cooldown after unlock so multi-day lock/unlock syncs fresh editions.
    Sync.request(false)
end

function playdate.deviceWillSleep()
    Sync.onLock()
    if scene == "CRAPS" then
        Craps.onLock()
    end
    if not Store.isDemo then
        Store.saveMeta()
    end
end

function playdate.gameWillTerminate()
    Sync.onTerminate()
    if scene == "CRAPS" then
        pcall(Craps.exit)
    end
    pcall(QRCode.close)
    if not Store.isDemo then
        Store.saveMeta(false)
    end
end

-- News Casino — Panic Playdate Entry Point, Lobby, Scene Manager & Lifecycle Hooks

import "CoreLibs/graphics"
import "CoreLibs/timer"
import "CoreLibs/qrcode"

import "logic"
import "store"
import "sync"
import "ui"
import "audio"
import "qrcode"
import "reader"
import "games/roulette"
import "games/craps"
import "games/slots"

local gfx <const> = playdate.graphics

local GAMES <const> = { "roulette", "craps", "slots" }
local BAY_X <const> = { 4, 134, 264 }          -- left edge of each lit bay sprite
local BAY_FPS <const> = 12
local DOOR_TIME <const> = 0.6

local scene = "LOBBY"        -- LOBBY | ROULETTE | CRAPS | SLOTS | READER
local returnGame = "ROULETTE"
local selectedGameIdx = 1
local lastKeptId = nil
local lastFrameMs = 0
local toastMsg = nil
local toastUntilMs = 0
local doorT = 0              -- the launch doors slide open over the first lobby frames
local baySinceMs = 0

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
    UI.wipe()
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
    UI.wipe()
    Reader.open(story, function(action, finishedStory)
        if action == "keep" then
            lastKeptId = finishedStory.id
        else
            lastKeptId = nil
        end

        -- If active edition is now empty, celebrate in Lobby!
        if #Store.getActivePool() == 0 then
            enterLobby()
            return
        end

        -- Otherwise return directly to the active casino game.
        UI.wipe()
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
    local game = GAMES[selectedGameIdx]
    Audio.play("select")
    UI.wipe()
    if game == "roulette" then
        scene = "ROULETTE"
        Roulette.enter(function(s) openStoryReader(s, "ROULETTE") end, enterLobby, lastKeptId)
    elseif game == "craps" then
        scene = "CRAPS"
        Craps.enter(function(s) openStoryReader(s, "CRAPS") end, enterLobby, lastKeptId)
    elseif game == "slots" then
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
    -- Playdate allows three items. The demo wire stays on [B] while no edition is loaded.
    menu:addCheckmarkMenuItem("Sound", Audio.enabled, function(on)
        Audio.setEnabled(on)
        if on then
            Audio.play("nav")
        end
    end)
end

local function selectGame(step)
    selectedGameIdx = (selectedGameIdx - 1 + step) % #GAMES + 1
    baySinceMs = playdate.getCurrentTimeMilliseconds()
    Audio.play("nav", 1, 0.94 + selectedGameIdx * 0.05)
end

local function switchShoe(mode)
    Store.setShoeMode(mode)
    Audio.play("paper", 1.4)
    Audio.play("nav", 0.7)
end

local function updateLobby()
    if Store.hasPendingEdition() then
        local _, needsFollowupRefresh = Store.applyPendingEdition()
        showToast("New wire synced!", 1600)
        Audio.play("ding")
        -- Only re-sync immediately when a deferred download aged past cooldown under a plausible clock.
        if needsFollowupRefresh and Sync.state == "IDLE" then
            Sync.request(false)
        end
    end

    local dailyCount = Store.getDailyCount()
    local backCount = Store.getBackCount()

    -- Up / Down swaps between Today's Wire and Back Issues.
    local mode = Store.getShoeMode()
    if playdate.buttonJustPressed(playdate.kButtonUp) or playdate.buttonJustPressed(playdate.kButtonDown) then
        if mode == "back" then
            switchShoe("daily")
        elseif backCount > 0 then
            switchShoe("back")
        else
            Audio.play("back")
            showToast("No back issues yet", 1400)
        end
    end

    if #Store.getActivePool() == 0 then
        if playdate.buttonJustPressed(playdate.kButtonA) then
            if Store.getShoeMode() == "daily" and backCount > 0 then
                switchShoe("back")
            elseif Store.getShoeMode() == "back" and dailyCount > 0 then
                switchShoe("daily")
            else
                Sync.request(true)
                Audio.play("select")
            end
        elseif not Store.hasEdition() and playdate.buttonJustPressed(playdate.kButtonB) then
            if Store.loadDemoEdition() then
                Audio.play("ding")
                showToast("Demo wire loaded!", 1600)
            else
                showToast("No demo bundled", 1500)
            end
        end
        return
    end

    if playdate.buttonJustPressed(playdate.kButtonLeft) then
        selectGame(-1)
    elseif playdate.buttonJustPressed(playdate.kButtonRight) then
        selectGame(1)
    elseif playdate.buttonJustPressed(playdate.kButtonA) then
        launchSelectedGame()
    end
end

-- Sync / demo / stale-edition badge, or nil when there is nothing worth saying.
local function statusBadge()
    local badge = Sync.statusText
    local nominal = (badge == nil or badge == "" or badge == "Cached" or badge == "Synced")
    if nominal and not Sync.isActive() then
        if Store.isDemo then
            return "Demo"
        end
        return Store.getEditionAgeText() or ((badge == "Synced") and badge or nil)
    end
    return badge
end

local function drawShoeTab(x, title, line, active)
    UI.image(active and "lobby/tab-on" or "lobby/tab-off"):draw(x, 193)
    local ink = active and "black" or "white"
    UI.text(title, x + 40, 196, "bold", ink)
    UI.text(line, x + 40, 209, "small", ink)
end

local function drawNotice(plaque, line, hintB, hintA)
    UI.image(plaque):draw(36, 38)
    UI.text(line, 200, 124, "bold", "white", UI.CENTER)
    if hintB then
        UI.text("B  " .. hintB, 64, 150, "bold", "white")
        UI.text("A  " .. hintA, 336, 150, "bold", "white", UI.RIGHT)
    else
        UI.text("A  " .. hintA, 200, 150, "bold", "white", UI.CENTER)
    end
end

local function drawLobby()
    local dailyCount = Store.getDailyCount()
    local backCount = Store.getBackCount()
    local mode = Store.getShoeMode()
    local open = #Store.getActivePool() > 0

    UI.image("lobby/floor"):draw(0, 0)
    if open then
        local bay = UI.table("lobby/bay" .. selectedGameIdx)
        local frame = math.floor((playdate.getCurrentTimeMilliseconds() - baySinceMs) * BAY_FPS / 1000)
        bay:drawImage(frame % #bay + 1, BAY_X[selectedGameIdx], 45)
    end
    UI.table("lobby/signbulbs"):drawImage(UI.tick(open and 10 or 3) % 3 + 1, 56, 35)

    drawShoeTab(8, "TODAY'S WIRE", (dailyCount == 0) and "All read" or (dailyCount .. " to read"), mode == "daily")
    drawShoeTab(204, "BACK ISSUES", (backCount == 0) and "All read" or (backCount .. " to read"), mode == "back")

    if not Store.hasEdition() then
        drawNotice("lobby/nowire", "Get today's news, or try the demo.", "DEMO", "SYNC")
    elseif not open then
        if mode == "daily" and backCount > 0 then
            drawNotice("lobby/closed", "Today's edition is complete.", nil, "PLAY BACK ISSUES")
        elseif mode == "back" and dailyCount > 0 then
            drawNotice("lobby/closed", "Back issues are complete.", nil, "PLAY TODAY'S WIRE")
        else
            drawNotice("lobby/closed", "All caught up. See you tomorrow.", nil, "SYNC NOW")
        end
    end

    local hint = open and "LEFT/RIGHT game" or ""
    if backCount > 0 or mode == "back" then
        hint = (open and (hint .. "   ") or "") .. "UP/DOWN edition"
    end
    UI.text(hint, 10, 227, "small", "white")
    local badge = statusBadge()
    if badge then
        UI.text(badge, 262, 227, "small", "white", UI.CENTER)
    end
    if open then
        UI.text("A  PLAY", 390, 226, "bold", "white", UI.RIGHT)
    end
end

-- The launcher's last frame is these doors shut, so the app appears to open straight from it.
local function drawDoors(dt)
    if doorT >= DOOR_TIME then
        return
    end
    if doorT == 0 then
        Audio.play("doors")
    end
    doorT = doorT + math.min(dt, 0.05)
    local u = math.min(1, doorT / DOOR_TIME)
    local slide = math.floor(200 * u * u * (3 - 2 * u))
    UI.image("common/door-left"):draw(-slide, 0)
    UI.image("common/door-right"):draw(200 + slide, 0)
end

-- Boot initialization
local function initApp()
    math.randomseed(playdate.getSecondsSinceEpoch())
    playdate.display.setRefreshRate(30)
    UI.init()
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

    -- Required every frame for CoreLibs/qrcode.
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
        UI.drawToast(toastMsg)
    else
        toastMsg = nil
    end
    UI.finishFrame()
    drawDoors(dt)
end

function playdate.gameWillPause()
    Audio.stopLoops()
    UI.calm = playdate.getReduceFlashing and playdate.getReduceFlashing() or false
end

-- Lifecycle hooks (lock button fires deviceWillLock; low battery fires deviceWillSleep).
function playdate.deviceWillLock()
    Audio.stopLoops()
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
    Audio.stopLoops()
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

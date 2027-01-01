-- Zero-scroll wire card story reader (with automatic crank/D-pad scroll fallback on overflow).
-- Locked controls: [A] Done (dismiss), [B] Keep Unread, [Up/Right] QR.
-- The card feeds in like a teleprinter sheet; Done lands a rubber stamp before it leaves.

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"
import "ui"
import "qrcode"

local gfx <const> = playdate.graphics

Reader = {}

Reader.story = nil
Reader.scrollY = 0
Reader.maxScrollY = 0
Reader.enteredMs = 0
Reader.onFinish = nil   -- callback(action: "done" | "keep", story)

local TEXT_X <const> = 14
local TEXT_W <const> = 372
local HEAD_Y <const> = 39
local HEAD_LEAD <const> = 20
local BODY_LEAD <const> = 18
local SOURCES_Y <const> = 201        -- capitals top
local FOOTER_Y <const> = 216
local PAGE_Y <const> = 33            -- everything below the masthead slides as one sheet
local FEED_TIME <const> = 0.30
local STAMP_HIT <const> = 0.10
local STAMP_HOLD <const> = 0.62
local EXIT_TIME <const> = 0.16

local page = nil         -- pre-rendered sheet: headline, rule and sources
local body = nil         -- pre-rendered body text, scrolled only when it overflows
local bodyY, viewH = 0, 0
local ageText, topicText = "", ""
local feedT = 0
local feedTicks = 0
local stampT = nil       -- seconds since A was pressed, nil while reading
local stampHit = false

local function renderPage(story)
    local head = UI.wrap(story.headline or "", TEXT_W, "head", true)
    local headLines = math.min(#head, 2)
    bodyY = HEAD_Y + headLines * HEAD_LEAD + 11
    viewH = SOURCES_Y - 5 - bodyY

    page = gfx.image.new(400, FOOTER_Y - PAGE_Y, gfx.kColorWhite)
    gfx.pushContext(page)
    for i = 1, headLines do
        local line = head[i]
        if i == 2 and #head > 2 then
            line = UI.truncate(line .. " " .. head[3], TEXT_W, "head")
        end
        UI.text(line, TEXT_X, HEAD_Y - PAGE_Y + (i - 1) * HEAD_LEAD, "head")
    end
    gfx.setColor(gfx.kColorBlack)
    local ruleY = bodyY - PAGE_Y - 8
    gfx.drawLine(12, ruleY, 387, ruleY)
    gfx.drawLine(12, ruleY + 2, 387, ruleY + 2)
    UI.text(UI.truncate(story.sources or "Wire", TEXT_W, "bold"), TEXT_X, SOURCES_Y - PAGE_Y, "bold")
    gfx.popContext()

    local lines = UI.wrap(story.blurb or "", TEXT_W, "body")
    -- Close up the leading a little before resorting to scrolling.
    local lead = BODY_LEAD
    if #lines * lead > viewH and #lines * (lead - 1) <= viewH + 2 then
        lead = lead - 1
    end
    local textH = math.max(1, #lines) * lead + 2
    body = gfx.image.new(TEXT_W + 4, textH, gfx.kColorWhite)
    gfx.pushContext(body)
    for i = 1, #lines do
        UI.text(lines[i], 0, (i - 1) * lead, "body")
    end
    gfx.popContext()
    local overflow = textH - 4 - viewH
    Reader.maxScrollY = (overflow > 0) and (overflow + 4) or 0
end

function Reader.open(story, onFinish)
    Reader.story = story
    Reader.scrollY = 0
    Reader.enteredMs = playdate.getCurrentTimeMilliseconds()
    Reader.onFinish = onFinish
    feedT, feedTicks, stampT, stampHit = 0, 0, nil, false
    QRCode.close()
    -- Flush accumulated crank movement from previous scene.
    playdate.getCrankChange()
    topicText = string.upper(tostring(story.topic or "WIRE"))
    ageText = string.upper(Logic.formatRelativeAge(story.timestamp, Store.unixNow()))
    renderPage(story)
    Audio.play("paper")
end

function Reader.close()
    QRCode.close()
    Reader.story = nil
    Reader.onFinish = nil
    page, body, stampT = nil, nil, nil
end

local function finish(action)
    local finishedStory = Reader.story
    local cb = Reader.onFinish
    Reader.close()
    if cb then
        cb(action, finishedStory)
    end
end

local function updateStamp(dt)
    stampT = stampT + dt
    if not stampHit and stampT >= STAMP_HIT then
        stampHit = true
        Audio.play("stamp")
        UI.shake(3, 80)
    elseif stampHit and playdate.buttonJustPressed(playdate.kButtonA) then
        finish("done")
        return
    end
    if stampT >= STAMP_HOLD + EXIT_TIME then
        finish("done")
    end
end

function Reader.update(dt)
    if not Reader.story then
        return
    end
    if QRCode.active then
        QRCode.update()
        return
    end
    if stampT then
        updateStamp(dt)
        return
    end

    if feedT < FEED_TIME then
        feedT = math.min(FEED_TIME, feedT + dt)
        local ticks = math.floor(feedT / FEED_TIME * 5)
        if ticks > feedTicks then
            feedTicks = ticks
            Audio.play("type", 1, 0.95 + math.random() * 0.12)
        end
    end

    -- 200ms scene-entry debounce so game spin/roll inputs cannot accidentally dismiss a card.
    if (playdate.getCurrentTimeMilliseconds() - Reader.enteredMs) < 200 then
        playdate.getCrankChange()
        return
    end

    -- Optional crank / D-pad vertical scrolling when text overflows.
    if Reader.maxScrollY > 0 then
        local crankDelta = playdate.getCrankChange()
        if crankDelta ~= 0 then
            Reader.scrollY = math.max(0, math.min(Reader.maxScrollY, Reader.scrollY + crankDelta * 0.5))
        end
        if playdate.buttonIsPressed(playdate.kButtonDown) then
            Reader.scrollY = math.min(Reader.maxScrollY, Reader.scrollY + 120 * dt)
        elseif playdate.buttonIsPressed(playdate.kButtonUp) and Reader.scrollY > 0 then
            Reader.scrollY = math.max(0, Reader.scrollY - 120 * dt)
        end
    end

    -- [Up] (when at top) or [Right] opens on-demand QR code.
    if playdate.buttonJustPressed(playdate.kButtonRight)
        or (playdate.buttonJustPressed(playdate.kButtonUp) and Reader.scrollY <= 1) then
        Audio.play("nav")
        QRCode.open(Reader.story)
        return
    end

    -- [A] Done — permanently dismiss story. Saved before the stamp plays, so nothing is lost
    -- if the device locks mid-animation.
    if playdate.buttonJustPressed(playdate.kButtonA) then
        if Store.dismissStory(Reader.story.id) then
            stampT = 0
        else
            Audio.play("back")
            finish("keep")
        end
        return
    end

    -- [B] Keep Unread — return without dismissing.
    if playdate.buttonJustPressed(playdate.kButtonB) then
        Audio.play("paper")
        finish("keep")
    end
end

function Reader.draw()
    if not Reader.story then
        return
    end
    if QRCode.active then
        QRCode.draw()
        return
    end

    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(0, 0, 400, 240)
    gfx.setColor(gfx.kColorBlack)

    -- Sheet offset: feeds up from the slot, then flies up off the desk once stamped.
    local dy = 0
    if feedT < FEED_TIME then
        local left = 1 - feedT / FEED_TIME
        dy = math.floor(183 * left * left)
    elseif stampT and stampT > STAMP_HOLD then
        local u = (stampT - STAMP_HOLD) / EXIT_TIME
        dy = -math.floor(190 * u * u)
    end

    gfx.setClipRect(0, PAGE_Y, 400, FOOTER_Y - PAGE_Y)
    page:draw(0, PAGE_Y + dy)
    if Reader.maxScrollY > 0 then
        gfx.setClipRect(0, math.max(PAGE_Y, bodyY + dy), 400, math.max(0, math.min(viewH, FOOTER_Y - bodyY - dy)))
    end
    body:draw(TEXT_X, bodyY + dy - math.floor(Reader.scrollY))
    if stampT then
        local frame = (stampT < STAMP_HIT * 0.5) and 1 or ((stampT < STAMP_HIT) and 2 or 3)
        gfx.setClipRect(0, PAGE_Y, 400, FOOTER_Y - PAGE_Y)
        UI.table("reader/stamp"):drawImage(frame, 184, 92 + dy)
    end
    gfx.clearClipRect()

    -- Minimal scrollbar only when text overflows.
    if Reader.maxScrollY > 0 and dy == 0 then
        gfx.drawLine(393, bodyY, 393, bodyY + viewH)
        local thumbH = math.max(12, math.floor(viewH * viewH / (viewH + Reader.maxScrollY)))
        gfx.fillRect(392, bodyY + math.floor((viewH - thumbH) * Reader.scrollY / Reader.maxScrollY), 3, thumbH)
    end

    UI.image("reader/head"):draw(0, 0)
    UI.text(topicText, 12, 9, "bold", "white")
    UI.text(ageText, 388, 9, "bold", "white", UI.RIGHT)
    -- Key legend (spatially matched to the hardware: D-pad left, B centre-right, A far right).
    UI.image("reader/keys"):draw(0, FOOTER_Y)
end

return Reader

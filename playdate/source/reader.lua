-- Zero-scroll wire card story reader (with automatic crank/D-pad scroll fallback on overflow).
-- Locked controls: [A] Done (dismiss), [B] Keep Unread, [Up/Right] QR.

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"
import "qrcode"

local gfx <const> = playdate.graphics

Reader = {}

Reader.story = nil
Reader.scrollY = 0
Reader.maxScrollY = 0
Reader.enteredMs = 0
Reader.onFinish = nil   -- callback(action: "done" | "keep", story)

local BODY_X <const> = 14
local BODY_W <const> = 368
local BODY_Y_DEFAULT <const> = 86
local FOOTER_Y <const> = 214

local function measureLayout(story)
    local hl = "*" .. Logic.escapeMarkup(story.headline or "") .. "*"
    local _, hlH = gfx.getTextSizeForMaxWidth(hl, BODY_W)
    hlH = math.min(math.max(hlH, 20), 46)

    local bodyY = 34 + hlH + 10
    local sourcesY = FOOTER_Y - 22
    local viewH = math.max(48, sourcesY - bodyY - 6)

    local blurb = Logic.escapeMarkup(story.blurb or "")
    local _, textH = gfx.getTextSizeForMaxWidth(blurb, BODY_W)
    local maxScroll = math.max(0, textH - viewH)
    return hl, hlH, bodyY, viewH, sourcesY, blurb, textH, maxScroll
end

function Reader.open(story, onFinish)
    Reader.story = story
    Reader.scrollY = 0
    Reader.enteredMs = playdate.getCurrentTimeMilliseconds()
    Reader.onFinish = onFinish
    QRCode.close()
    -- Flush accumulated crank movement from previous scene.
    playdate.getCrankChange()

    local _, _, _, _, _, _, _, maxScroll = measureLayout(story)
    Reader.maxScrollY = maxScroll
end

function Reader.close()
    QRCode.close()
    Reader.story = nil
    Reader.onFinish = nil
end

function Reader.update(dt)
    if not Reader.story then
        return
    end
    if QRCode.active then
        QRCode.update()
        return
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
        Audio.uiBlip()
        QRCode.open(Reader.story)
        return
    end

    -- [A] Done — permanently dismiss story.
    if playdate.buttonJustPressed(playdate.kButtonA) then
        local finishedStory = Reader.story
        local cb = Reader.onFinish
        local dismissedOk = Store.dismissStory(finishedStory.id)
        if dismissedOk then
            Audio.stampDone()
        else
            Audio.uiBlip()
        end
        Reader.close()
        if cb then
            cb(dismissedOk and "done" or "keep", finishedStory)
        end
        return
    end

    -- [B] Keep Unread — return without dismissing.
    if playdate.buttonJustPressed(playdate.kButtonB) then
        local finishedStory = Reader.story
        local cb = Reader.onFinish
        Audio.uiBlip()
        Reader.close()
        if cb then
            cb("keep", finishedStory)
        end
        return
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

    local s = Reader.story
    local hl, hlH, bodyY, viewH, sourcesY, blurb, textH, maxScroll = measureLayout(s)
    Reader.maxScrollY = maxScroll

    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(0, 0, 400, 240)
    gfx.setColor(gfx.kColorBlack)

    -- Top bar: inverted topic pill + relative age.
    local topicTag = string.upper(tostring(s.topic or "WIRE"))
    local tagW = gfx.getTextSize("*" .. topicTag .. "*") + 12
    gfx.fillRoundRect(12, 8, tagW, 18, 2)
    gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
    gfx.drawText("*" .. topicTag .. "*", 18, 10)
    gfx.setImageDrawMode(gfx.kDrawModeCopy)

    local ageStr = Logic.formatRelativeAge(s.timestamp, Store.unixNow())
    gfx.drawTextAligned(ageStr, 388, 10, kTextAlignment.right)

    -- Bold headline (2 lines max).
    gfx.drawTextInRect(hl, BODY_X, 34, BODY_W, hlH + 4)

    -- Crisp divider.
    gfx.drawLine(12, bodyY - 5, 388, bodyY - 5)

    -- Clipped blurb viewport (zero-scroll on normal cards; scrollable if overflow).
    gfx.setClipRect(BODY_X, bodyY, BODY_W, viewH)
    gfx.drawTextInRect(blurb, BODY_X, bodyY - math.floor(Reader.scrollY), BODY_W, textH + 8)
    gfx.clearClipRect()

    -- Minimal scrollbar only when text overflows.
    if maxScroll > 0 then
        local trackX = 390
        gfx.drawLine(trackX, bodyY, trackX, bodyY + viewH)
        local thumbH = math.max(12, math.floor(viewH * (viewH / textH)))
        local thumbY = bodyY + math.floor((viewH - thumbH) * (Reader.scrollY / maxScroll))
        gfx.fillRect(trackX - 1, thumbY, 3, thumbH)
    end

    -- Sources strip.
    local srcText = Logic.escapeMarkup(s.sources or "Wire")
    gfx.drawText(srcText, BODY_X, sourcesY)

    -- Bottom action bar (spatially matched to Playdate hardware: D-pad left, B center-right, A far-right).
    gfx.fillRect(0, FOOTER_Y, 400, 26)
    gfx.setImageDrawMode(gfx.kDrawModeFillWhite)
    gfx.drawText("*[>]* QR", 14, FOOTER_Y + 5)
    gfx.drawTextAligned("*[B]* Keep", 242, FOOTER_Y + 5, kTextAlignment.center)
    gfx.drawTextAligned("*[A]* Done", 386, FOOTER_Y + 5, kTextAlignment.right)
    gfx.setImageDrawMode(gfx.kDrawModeCopy)
end

return Reader

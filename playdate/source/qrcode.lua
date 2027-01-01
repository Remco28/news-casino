-- On-demand 1-bit QR overlay using Playdate SDK's built-in CoreLibs/qrcode.
-- Requires CoreLibs/timer and playdate.timer.updateTimers() every frame.
-- Places caption beside the QR code so all four sides keep >= 4 modules of white quiet zone.

import "CoreLibs/graphics"
import "CoreLibs/timer"
import "CoreLibs/qrcode"
import "store"
import "audio"
import "ui"

local gfx <const> = playdate.graphics

QRCode = {}

local PANEL_X <const> = 244
local ENCODE_BUDGET_MS <const> = 18
local HELP_LINES <const> = { "Point your phone", "camera at the code", "for the full story", "and its sources." }

QRCode.active = false
QRCode.story = nil
QRCode.image = nil
QRCode.errMsg = nil
QRCode.timer = nil
QRCode.enteredMs = 0

function QRCode.open(story)
    QRCode.close()
    QRCode.active = true
    QRCode.story = story
    QRCode.image = nil
    QRCode.errMsg = nil
    QRCode.enteredMs = playdate.getCurrentTimeMilliseconds()

    local url = Store.getStoryUrl(story.id)
    local targetId = story.id
    QRCode.timer = gfx.generateQRCode(url, 180, function(img, err)
        if not QRCode.active or not QRCode.story or QRCode.story.id ~= targetId then
            return
        end
        QRCode.timer = nil
        if img then
            QRCode.image = img
        else
            QRCode.errMsg = tostring(err or "QR error")
        end
    end)
end

function QRCode.close()
    if QRCode.timer then
        pcall(function()
            QRCode.timer:remove()
        end)
        QRCode.timer = nil
    end
    QRCode.active = false
    QRCode.story = nil
    QRCode.image = nil
    QRCode.errMsg = nil
end

-- CoreLibs encodes one small slice per timer tick, about 280 ticks (9 s) for our URLs.
-- Run further slices while this frame has time left.
local function developFaster()
    local startMs = playdate.getCurrentTimeMilliseconds()
    while QRCode.timer and playdate.getCurrentTimeMilliseconds() - startMs < ENCODE_BUDGET_MS do
        QRCode.timer.timerEndedCallback(QRCode.timer)
    end
end

function QRCode.update()
    if not QRCode.active then
        return false
    end
    developFaster()
    -- Brief debounce on open so the opening press never immediately closes the modal.
    local ready = (playdate.getCurrentTimeMilliseconds() - QRCode.enteredMs) > 180
    if ready and (playdate.buttonJustPressed(playdate.kButtonA) or playdate.buttonJustPressed(playdate.kButtonB)) then
        Audio.play("back")
        QRCode.close()
        return false
    end
    return true
end

function QRCode.draw()
    if not QRCode.active then
        return
    end
    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(0, 0, 400, 240)
    gfx.setColor(gfx.kColorBlack)

    -- Deco side panel. Everything left of PANEL_X stays white: that is the quiet zone.
    UI.image("reader/scan"):draw(PANEL_X, 0)
    local cx <const> = PANEL_X + 78
    for i = 1, #HELP_LINES do
        UI.text(HELP_LINES[i], cx, 72 + (i - 1) * 16, "small", "white", UI.CENTER)
    end
    if QRCode.story then
        UI.text("STORY", cx, 160, "small", "white", UI.CENTER)
        UI.text(tostring(QRCode.story.id), cx, 176, "small", "white", UI.CENTER)
    end
    UI.text("A OR B  BACK", cx, 208, "bold", "white", UI.CENTER)

    if QRCode.image then
        local w, h = QRCode.image:getSize()
        QRCode.image:draw(math.floor((PANEL_X - w) / 2), math.floor((240 - h) / 2))
    elseif QRCode.errMsg then
        UI.text("QR ERROR", PANEL_X / 2, 100, "bold", "black", UI.CENTER)
        UI.text(UI.truncate(QRCode.errMsg, PANEL_X - 24, "small"), PANEL_X / 2, 122, "small", "black", UI.CENTER)
    else
        UI.text("DEVELOPING...", PANEL_X / 2, 114, "bold", "black", UI.CENTER)
    end
end

return QRCode

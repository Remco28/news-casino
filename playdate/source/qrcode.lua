-- On-demand 1-bit QR overlay using Playdate SDK's built-in CoreLibs/qrcode.
-- Requires CoreLibs/timer and playdate.timer.updateTimers() every frame.
-- Places caption beside the QR code so all four sides keep >= 4 modules of white quiet zone.

import "CoreLibs/graphics"
import "CoreLibs/timer"
import "CoreLibs/qrcode"
import "store"

local gfx <const> = playdate.graphics

QRCode = {}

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

function QRCode.update()
    if not QRCode.active then
        return false
    end
    -- Brief debounce on open so the opening press never immediately closes the modal.
    local ready = (playdate.getCurrentTimeMilliseconds() - QRCode.enteredMs) > 180
    if ready and (playdate.buttonJustPressed(playdate.kButtonA) or playdate.buttonJustPressed(playdate.kButtonB)) then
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

    if QRCode.image then
        local w, h = QRCode.image:getSize()
        -- Place QR code on left-center with generous >= 26px white quiet zone on all 4 sides.
        local qx = math.max(24, math.floor((236 - w) / 2))
        local qy = math.max(24, math.floor((240 - h) / 2))
        QRCode.image:draw(qx, qy)

        -- Right-side caption panel (never intrudes on QR quiet zone).
        local rx = math.max(qx + w + 22, 238)
        gfx.drawLine(rx - 10, 28, rx - 10, 212)
        gfx.drawText("*READ ON PHONE*", rx, 36)
        gfx.drawTextInRect("Point your phone camera at the code to read the full multi-source article.", rx, 62, 390 - rx, 96)
        if QRCode.story then
            gfx.drawText("ID: " .. tostring(QRCode.story.id), rx, 166)
        end
        gfx.drawText("*[B/A]* Back", rx, 198)
    elseif QRCode.errMsg then
        gfx.drawTextAligned("*QR Error*", 200, 88, kTextAlignment.center)
        gfx.drawTextAligned(QRCode.errMsg, 200, 114, kTextAlignment.center)
        gfx.drawTextAligned("[A/B] Return to Story", 200, 150, kTextAlignment.center)
    else
        gfx.drawTextAligned("*Generating QR...*", 200, 102, kTextAlignment.center)
        gfx.drawTextAligned("Preparing phone link", 200, 128, kTextAlignment.center)
    end
end

return QRCode

-- Shared Wire Room presentation kit: cached sprites, fonts, text wrapping, screen shake,
-- scene wipe, coin bursts and toasts. Sprites are baked by playdate/art/build_art.py.

import "CoreLibs/graphics"
import "logic"

local gfx <const> = playdate.graphics

UI = {}

UI.LEFT = kTextAlignment.left
UI.CENTER = kTextAlignment.center
UI.RIGHT = kTextAlignment.right

UI.fonts = {}
UI.calm = false            -- mirrors the system "Reduce Flashing" setting
UI.topicIndex = {}         -- topic name -> row in every topic sprite sheet

local CAP_TOP = {}         -- blank rows above the capitals, so callers can pass cap-top y
local images, tables = {}, {}
local shakeUntil, shakeSize = 0, 0
local shaking = false
local wipeStart = nil
local WIPE_MS <const> = 220

local function loadFont(name, file, capTop)
    local font = gfx.font.new("fonts/" .. file)
    assert(font, "missing font " .. file)
    UI.fonts[name] = font
    CAP_TOP[name] = capTop
end

function UI.init()
    loadFont("bold", "Roobert-10-Bold", 2)
    loadFont("small", "Nontendo-Bold", 0)
    loadFont("head", "Newsleak-Serif-Bold", 0)
    loadFont("body", "Newsleak-Serif", 0)
    for i = 1, #Logic.TOPICS do
        UI.topicIndex[Logic.TOPICS[i]] = i
    end
    UI.calm = playdate.getReduceFlashing and playdate.getReduceFlashing() or false
end

function UI.image(path)
    local img = images[path]
    if not img then
        img = gfx.image.new("images/" .. path)
        assert(img, "missing image " .. path)
        images[path] = img
    end
    return img
end

function UI.table(path)
    local t = tables[path]
    if not t then
        t = gfx.imagetable.new("images/" .. path)
        assert(t, "missing image table " .. path)
        tables[path] = t
    end
    return t
end

-- Draw one line. y is the top of the capitals. ink: "white" or "black" (default).
function UI.text(str, x, y, fontName, ink, align)
    gfx.setImageDrawMode(ink == "white" and gfx.kDrawModeFillWhite or gfx.kDrawModeFillBlack)
    UI.fonts[fontName]:drawTextAligned(str, x, y - CAP_TOP[fontName], align or UI.LEFT)
    gfx.setImageDrawMode(gfx.kDrawModeCopy)
end

-- Small caption on its own black strip, readable over dithered artwork.
function UI.hint(str, cx, y)
    local w = UI.fonts.small:getTextWidth(str) + 16
    gfx.setColor(gfx.kColorBlack)
    gfx.fillRect(cx - math.floor(w / 2), y, w, 18)
    UI.text(str, cx, y + 4, "small", "white", UI.CENTER)
end

local function breakLines(str, maxW, font)
    local lines, line = {}, ""
    for word in string.gmatch(str, "%S+") do
        while font:getTextWidth(word) > maxW and #word > 1 do   -- unbreakable token: split it
            local n = #word - 1
            while n > 1 and font:getTextWidth(word:sub(1, n)) > maxW do
                n = n - 1
            end
            if line ~= "" then
                lines[#lines + 1] = line
                line = ""
            end
            lines[#lines + 1] = word:sub(1, n)
            word = word:sub(n + 1)
        end
        local joined = (line == "") and word or (line .. " " .. word)
        if font:getTextWidth(joined) > maxW then
            lines[#lines + 1] = line
            line = word
        else
            line = joined
        end
    end
    if line ~= "" then
        lines[#lines + 1] = line
    end
    return lines
end

-- Word wrap. With balance, narrows the measure so a headline never leaves one orphan word.
function UI.wrap(str, maxW, fontName, balance)
    local font = UI.fonts[fontName]
    local lines = breakLines(str, maxW, font)
    if balance and #lines > 1 then
        for w = math.floor(maxW / 2), maxW, 8 do
            local tighter = breakLines(str, w, font)
            if #tighter == #lines then
                return tighter
            end
        end
    end
    return lines
end

function UI.truncate(str, maxW, fontName)
    local font = UI.fonts[fontName]
    if font:getTextWidth(str) <= maxW then
        return str
    end
    local n = #str
    while n > 1 and font:getTextWidth(str:sub(1, n) .. "...") > maxW do
        n = n - 1
    end
    return str:sub(1, n) .. "..."
end

-- Marquee clock: 0-based frame counter at the given rate.
function UI.tick(fps)
    return math.floor(playdate.getCurrentTimeMilliseconds() * fps / 1000)
end

-- True on alternating beats for celebration flashes; steady when Reduce Flashing is on.
function UI.blink(fps)
    return UI.calm or UI.tick(fps or 9) % 2 == 0
end

function UI.shake(pixels, ms)
    if UI.calm then
        return
    end
    shakeSize = pixels
    shakeUntil = playdate.getCurrentTimeMilliseconds() + (ms or 90)
end

function UI.wipe()
    wipeStart = playdate.getCurrentTimeMilliseconds()
end

-- Called last every frame: scene wipe plus display shake.
function UI.finishFrame()
    local now = playdate.getCurrentTimeMilliseconds()
    if wipeStart then
        local u = (now - wipeStart) / WIPE_MS
        if u >= 1 or u < 0 then
            wipeStart = nil
        else
            gfx.setColor(gfx.kColorBlack)
            for i = 0, 9 do        -- ten shutters open from the left
                local w = math.floor(40 * math.min(1, math.max(0, 1.0 + i * 0.06 - 1.6 * u)))
                if w > 0 then
                    gfx.fillRect(i * 40 + 40 - w, 0, w, 240)
                end
            end
        end
    end
    if now < shakeUntil then
        shaking = true
        playdate.display.setOffset(0, (UI.tick(30) % 2 == 0) and shakeSize or -shakeSize)
    elseif shaking then
        shaking = false
        playdate.display.setOffset(0, 0)
    end
end

-- ---------------------------------------------------------------- coin burst
UI.coins = {}

local COIN_GRAVITY <const> = 430

function UI.burstCoins(n, x, y, spread)
    for i = 1, n do
        UI.coins[#UI.coins + 1] = {
            x = x, y = y,
            vx = (math.random() * 2 - 1) * spread,
            vy = -(130 + math.random() * 150),
            wait = math.random() * 0.45,
            spin = math.random(0, 7),
        }
    end
end

function UI.clearCoins()
    UI.coins = {}
end

function UI.updateCoins(dt)
    for i = #UI.coins, 1, -1 do
        local c = UI.coins[i]
        if c.wait > 0 then
            c.wait = c.wait - dt
        else
            c.x = c.x + c.vx * dt
            c.y = c.y + c.vy * dt
            c.vy = c.vy + COIN_GRAVITY * dt
            c.spin = c.spin + 22 * dt
            if c.y > 250 then
                table.remove(UI.coins, i)
            end
        end
    end
end

function UI.drawCoins()
    if #UI.coins == 0 then
        return
    end
    local frames = UI.table("common/coin")
    for i = 1, #UI.coins do
        local c = UI.coins[i]
        if c.wait <= 0 then
            frames:drawImage(math.floor(c.spin) % 8 + 1, math.floor(c.x) - 10, math.floor(c.y) - 10)
        end
    end
end

-- ---------------------------------------------------------------- plates
local PLATE_WILD <const> = 7

-- Large black plate with the topic in deco capitals, centred on cx. nil topic means WILD!
function UI.topicPlate(topic, cx, y)
    local row = topic and UI.topicIndex[topic] or PLATE_WILD
    UI.table("common/plates"):drawImage(row, cx - 78, y)
end

function UI.drawToast(msg)
    local w = UI.fonts.bold:getTextWidth(msg) + 28
    local x = math.floor((400 - w) / 2)
    gfx.setColor(gfx.kColorBlack)
    gfx.fillRect(x - 2, 104, w + 4, 30)
    gfx.setColor(gfx.kColorWhite)
    gfx.fillRect(x, 106, w, 26)
    gfx.setColor(gfx.kColorBlack)
    gfx.drawRect(x + 2, 108, w - 4, 22)
    UI.text(msg, 200, 114, "bold", "black", UI.CENTER)
end

-- Shown by a game that has nothing left to deal.
function UI.drawEmptyTable()
    gfx.setColor(gfx.kColorBlack)
    gfx.fillRect(70, 92, 260, 56)
    gfx.setColor(gfx.kColorWhite)
    gfx.drawRect(72, 94, 256, 52)
    UI.text("No unread stories here", 200, 104, "bold", "white", UI.CENTER)
    UI.text("Press B for the lobby", 200, 126, "small", "white", UI.CENTER)
end

return UI

-- News Roulette: screen-aligned 1-bit wedges (zero rotation shimmer) inside a baked chrome
-- housing, 24 pegs, a springy pointer, an ivory ball and dt-scaled crank physics.
-- The pointer decides the winner; the ball is show and always settles beneath it.

import "CoreLibs/graphics"
import "logic"
import "store"
import "audio"
import "ui"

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

-- Geometry must match WCX/WCY/WR in playdate/art/build_art.py.
local WHEEL_CX <const> = 121
local WHEEL_CY <const> = 124
local WHEEL_R <const> = 97
local CHIP_R <const> = 64
local PEG_COUNT <const> = 24
local PEG_STEP <const> = 360 / PEG_COUNT
local MIN_LAUNCH_VEL <const> = 140
local STOP_VEL <const> = 14
local FRICTION <const> = 0.974          -- per 1/60 s
local BALL_TRACK_R <const> = 105
local BALL_POCKET_R <const> = 84
local BALL_DROP_VEL <const> = 230       -- wheel speed at which the ball leaves the rim
local LAND_TIME <const> = 1.55
local SPOT_DELAY <const> = 0.22
local BOARD_X <const> = 248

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

-- Ball: mode REST | ORBIT | DROP, a = screen angle in degrees (-90 is 12 o'clock), r = radius.
local ball = { mode = "REST", a = -90, r = BALL_POCKET_R, speed = 0, dir = -1 }

local function restBall()
    ball.mode, ball.a, ball.r = "REST", -90, BALL_POCKET_R
end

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
    restBall()
    Roulette.refreshPool()
    Roulette.lastPegIndex = math.floor((Roulette.angle % 360) / PEG_STEP)
    -- Flush accumulated crank change from Lobby/Reader so entering never triggers a phantom spin.
    playdate.getCrankChange()
end

function Roulette.exit()
    Roulette.velocity = 0
    Roulette.armed = false
    Roulette.phase = "READY"
    Audio.stopLoop("roll")
end

function Roulette.isBusy()
    return Roulette.phase == "SPINNING" or Roulette.phase == "LANDED"
end

local function startSpin()
    Roulette.armed = true
    Roulette.phase = "SPINNING"
    ball.dir = (Roulette.velocity >= 0) and -1 or 1
    ball.speed = 430 + math.min(700, math.abs(Roulette.velocity)) * 0.35
    ball.mode, ball.r = "ORBIT", BALL_TRACK_R
    Audio.play("ball", 0.8, 1.1)
end

local function updateBall(dt)
    local speed = math.abs(Roulette.velocity)
    if ball.mode == "ORBIT" then
        ball.speed = math.max(260, ball.speed * (0.994 ^ (dt * 60)))
        ball.a = ball.a + ball.dir * ball.speed * dt
        Audio.loop("roll", 0.5 + math.min(0.5, speed / 1400))
        if speed < BALL_DROP_VEL then
            -- Time left until the wheel stops; the ball settles a little earlier.
            local left = math.log(math.max(speed, STOP_VEL + 1) / STOP_VEL) / (-60 * math.log(FRICTION))
            ball.dur = math.max(0.35, left * 0.74)
            ball.t = 0
            ball.from = ball.a
            local travel = ((-90 - ball.a) * ball.dir) % 360
            if travel < 190 then
                travel = travel + 360
            end
            ball.travel = travel
            ball.bounces = 0
            ball.mode = "DROP"
            Audio.stopLoop("roll")
        end
    elseif ball.mode == "DROP" then
        if speed > BALL_DROP_VEL * 1.35 then       -- the player cranked it up again
            ball.mode, ball.r = "ORBIT", BALL_TRACK_R
            return
        end
        ball.t = ball.t + dt
        local u = math.min(1, ball.t / ball.dur)
        ball.a = ball.from + ball.dir * ball.travel * (1 - (1 - u) * (1 - u))
        local d = math.max(0, (u - 0.25) / 0.75)
        ball.r = BALL_POCKET_R + math.abs(math.cos(d * math.pi * 3.5)) * (BALL_TRACK_R - BALL_POCKET_R) * (1 - d) * (1 - d)
        local bounce = math.floor(d * 3.5 + 0.5)
        if bounce > ball.bounces then
            ball.bounces = bounce
            Audio.play("ball", 1.0 - bounce * 0.2, 1 + bounce * 0.05)
        end
    end
end

-- One step of wheel physics. Returns true once an armed wheel has stopped.
local function advanceWheel(dt, silent)
    if math.abs(Roulette.velocity) > 0.1 then
        Roulette.angle = (Roulette.angle + Roulette.velocity * dt) % 360
        local curPeg = math.floor(Roulette.angle / PEG_STEP)
        if curPeg ~= Roulette.lastPegIndex then
            Roulette.lastPegIndex = curPeg
            if not silent then
                Roulette.flapperDeflect = (Roulette.velocity >= 0) and 10 or -10
                local speed = math.abs(Roulette.velocity)
                Audio.play("peg", 1.0 - math.min(0.45, speed / 2000), 0.92 + math.min(0.25, speed / 3200), 30)
            end
        end
        Roulette.velocity = Roulette.velocity * (FRICTION ^ (dt * 60))
    end
    -- Checked outside the velocity guard so counter-cranking to 0 always lands.
    return Roulette.armed and math.abs(Roulette.velocity) < STOP_VEL
end

local function land()
    Roulette.velocity = 0
    local sl = Logic.sliceAtPointer(Roulette.slices, Roulette.angle)
    Roulette.wonTopic = sl and sl.topic or nil
    Roulette.phase = "LANDED"
    Roulette.landTimer = LAND_TIME
    Roulette.spotPlayed = false
    restBall()
    Audio.stopLoop("roll")
    Audio.play("win")
end

local function dealStory()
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

function Roulette.update(dt)
    local clampedDt = math.min(dt, 0.05)

    -- The pointer springs back upright.
    if Roulette.flapperDeflect ~= 0 then
        Roulette.flapperDeflect = Roulette.flapperDeflect * (0.72 ^ (clampedDt * 60))
        if math.abs(Roulette.flapperDeflect) < 0.4 then
            Roulette.flapperDeflect = 0
        end
    end

    if #Roulette.slices == 0 then
        if playdate.buttonJustPressed(playdate.kButtonB) and Roulette.onExit then
            Audio.play("back")
            Roulette.onExit()
        end
        return
    end

    if Roulette.phase == "LANDED" then
        Roulette.landTimer = Roulette.landTimer - clampedDt
        if not Roulette.spotPlayed and LAND_TIME - Roulette.landTimer > SPOT_DELAY then
            Roulette.spotPlayed = true
            Audio.play("spot")
        end
        if Roulette.landTimer <= 0 or playdate.buttonJustPressed(playdate.kButtonA) then
            dealStory()
        end
        return
    end

    -- Back to Lobby when not spinning.
    if Roulette.phase == "READY" and playdate.buttonJustPressed(playdate.kButtonB) then
        Audio.play("back")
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
        if Roulette.phase == "READY" and math.abs(Roulette.velocity) >= MIN_LAUNCH_VEL then
            startSpin()
        end
    end

    if playdate.buttonJustPressed(playdate.kButtonA) then
        if Roulette.phase == "READY" then
            -- A-button fallback spin (wide range covers the full 360-degree wheel).
            Roulette.velocity = 620 + math.random(0, 440)
            startSpin()
        else
            -- A skips the show: run the same physics to its end at once.
            local guard = 0
            while not advanceWheel(1 / 30, true) and guard < 600 do
                guard = guard + 1
            end
            land()
            return
        end
    end

    local stopped = advanceWheel(clampedDt, false)
    if Roulette.phase == "SPINNING" then
        updateBall(clampedDt)
    end
    if stopped then
        land()
    elseif not Roulette.armed and math.abs(Roulette.velocity) < 5 then
        Roulette.velocity = 0
    end
end

local function drawWheel(winnerLit)
    local angle = Roulette.angle
    local rx, ry, diam = WHEEL_CX - WHEEL_R, WHEEL_CY - WHEEL_R, WHEEL_R * 2
    local active = winnerLit and Logic.sliceAtPointer(Roulette.slices, angle) or nil

    for i = 1, #Roulette.slices do
        local sl = Roulette.slices[i]
        if sl == active then
            gfx.setColor(gfx.kColorWhite)
        else
            gfx.setPattern(TOPIC_PATTERNS[sl.topic] or TOPIC_PATTERNS.World)
        end
        if #Roulette.slices == 1 then
            gfx.fillEllipseInRect(rx, ry, diam, diam)
        else
            gfx.fillEllipseInRect(rx, ry, diam, diam, sl.startAngle + angle, sl.endAngle + angle)
        end
    end

    UI.image("roulette/shade"):draw(WHEEL_CX - 92, WHEEL_CY - 92)

    if #Roulette.slices > 1 then
        for pass = 1, 2 do
            gfx.setColor(pass == 1 and gfx.kColorBlack or gfx.kColorWhite)
            gfx.setLineWidth(pass == 1 and 4 or 1)
            for i = 1, #Roulette.slices do
                local rad = math.rad(Roulette.slices[i].startAngle + angle - 90)
                gfx.drawLine(WHEEL_CX, WHEEL_CY, WHEEL_CX + math.cos(rad) * WHEEL_R, WHEEL_CY + math.sin(rad) * WHEEL_R)
            end
        end
        gfx.setLineWidth(1)
    end

    local pegImg = UI.image("roulette/peg")
    for p = 0, PEG_COUNT - 1 do
        local rad = math.rad(p * PEG_STEP + angle - 90)
        pegImg:draw(math.floor(WHEEL_CX + math.cos(rad) * 92.5 - 4.5), math.floor(WHEEL_CY + math.sin(rad) * 92.5 - 4.5))
    end

    local chips = UI.table("roulette/chips")
    for i = 1, #Roulette.slices do
        local sl = Roulette.slices[i]
        local mid = (sl.startAngle + sl.endAngle) / 2 + angle
        local rad = math.rad(mid - 90)
        local frame = math.floor((mid % 360) / 4 + 0.5) % 90
        chips:drawImage(((UI.topicIndex[sl.topic] or 1) - 1) * 90 + frame + 1,
            math.floor(WHEEL_CX + math.cos(rad) * CHIP_R - 17.5), math.floor(WHEEL_CY + math.sin(rad) * CHIP_R - 17.5))
    end

    UI.table("roulette/hub"):drawImage(math.floor((angle % 90) / 3) % 30 + 1, WHEEL_CX - 30, WHEEL_CY - 30)

    -- Ivory ball, with a streak while it races the rim.
    if ball.mode == "ORBIT" then
        gfx.setColor(gfx.kColorWhite)
        gfx.setLineWidth(3)
        local head = ball.a + 90
        if ball.dir > 0 then
            gfx.drawArc(WHEEL_CX, WHEEL_CY, ball.r, (head - 24) % 360, head % 360)
        else
            gfx.drawArc(WHEEL_CX, WHEEL_CY, ball.r, head % 360, (head + 24) % 360)
        end
        gfx.setLineWidth(1)
    end
    local brad = math.rad(ball.a)
    UI.image("roulette/ball"):draw(math.floor(WHEEL_CX + math.cos(brad) * ball.r - 6.5), math.floor(WHEEL_CY + math.sin(brad) * ball.r - 6.5))
end

local function drawBoard()
    local active = Logic.sliceAtPointer(Roulette.slices, Roulette.angle)
    local won = Roulette.phase == "LANDED"
    for i = 1, #Roulette.slices do
        local sl = Roulette.slices[i]
        local y = math.floor(53 + (i - 1) * 25.5)
        local lit = active ~= nil and active.topic == sl.topic and (not won or UI.blink(9))
        if lit then
            gfx.setColor(gfx.kColorWhite)
            gfx.fillRect(BOARD_X + 9, y, 128, 23)
        end
        gfx.setColor(gfx.kColorWhite)
        gfx.fillRect(BOARD_X + 13, y + 3, 18, 17)
        gfx.setColor(gfx.kColorBlack)
        gfx.drawRect(BOARD_X + 14, y + 4, 16, 15)
        gfx.setPattern(TOPIC_PATTERNS[sl.topic] or TOPIC_PATTERNS.World)
        gfx.fillRect(BOARD_X + 16, y + 6, 12, 11)
        local ink = lit and "black" or "white"
        UI.text(string.upper(sl.topic), BOARD_X + 37, y + 7, "bold", ink)
        UI.text(tostring(sl.count), BOARD_X + 131, y + 7, "bold", ink, UI.RIGHT)
    end
    local line
    if won and Roulette.wonTopic then
        line = "A  READ IT"
    elseif Roulette.phase == "SPINNING" then
        line = "A  SKIP"
    else
        line = "CRANK OR A TO SPIN"
    end
    UI.text(line, BOARD_X + 73, 213, "small", "white", UI.CENTER)
end

function Roulette.draw()
    UI.image("roulette/table"):draw(0, 0)
    if #Roulette.slices == 0 then
        UI.drawEmptyTable()
        return
    end

    local won = Roulette.phase == "LANDED"
    drawWheel(won and UI.blink(9))

    local lean = math.max(-10, math.min(10, Roulette.flapperDeflect))
    UI.table("roulette/flapper"):drawImage(math.floor(lean / 2 + 0.5) + 6, WHEEL_CX - 20, 0)

    drawBoard()

    if won then
        local t = LAND_TIME - Roulette.landTimer - SPOT_DELAY
        if t > 0 then
            UI.table("roulette/spot"):drawImage(math.min(3, math.floor(t / 0.07) + 1), 0, 0)
            UI.topicPlate(Roulette.wonTopic, WHEEL_CX, 103)
        end
    end
end

return Roulette

-- Iron-and-ivory sound kit: short ADPCM samples baked by playdate/art/build_sounds.py.
-- Every sound goes through here, so the System Menu "Sound" switch silences all of them.

Audio = {}

Audio.enabled = true

local SETTINGS_FILE <const> = "settings"

-- name = { voices, volume }. Extra voices let fast repeats overlap instead of cutting off.
local KIT <const> = {
    peg = { 3, 0.55 }, ratchet = { 2, 0.6 }, reeltick = { 3, 0.3 },
    release = { 1, 0.8 }, lock = { 2, 0.95 }, lockfinal = { 1, 1.0 },
    ball = { 2, 0.7 }, rattle1 = { 1, 0.6 }, rattle2 = { 1, 0.6 }, rattle3 = { 1, 0.6 },
    throw = { 1, 0.5 }, felt = { 3, 0.85 }, spot = { 1, 0.7 },
    win = { 1, 0.75 }, jackpot = { 1, 0.9 }, coins = { 1, 0.55 },
    stamp = { 1, 1.0 }, type = { 3, 0.45 }, paper = { 1, 0.3 },
    nav = { 2, 0.55 }, select = { 1, 0.7 }, back = { 1, 0.6 }, ding = { 1, 0.5 }, doors = { 1, 0.7 },
    whirr = { 1, 0.16 }, roll = { 1, 0.2 },
}

local voices = {}
local nextVoice = {}
local lastMs = {}

function Audio.init()
    local snd = playdate.sound
    if not snd then
        return
    end
    for name, spec in pairs(KIT) do
        local sample = snd.sample.new("sounds/" .. name)
        if sample then
            voices[name] = {}
            for i = 1, spec[1] do
                local player = snd.sampleplayer.new(sample)
                player:setVolume(spec[2])
                voices[name][i] = player
            end
            nextVoice[name] = 1
        end
    end
    local ok, saved = pcall(playdate.datastore.read, SETTINGS_FILE)
    if ok and type(saved) == "table" and saved.sound == false then
        Audio.enabled = false
    end
end

function Audio.setEnabled(on)
    Audio.enabled = on
    if not on then
        for _, set in pairs(voices) do
            for i = 1, #set do
                set[i]:stop()
            end
        end
    end
    pcall(playdate.datastore.write, { sound = on }, SETTINGS_FILE, false)
end

-- volume scales the kit level; minGapMs drops repeats that would smear into a buzz.
function Audio.play(name, volume, rate, minGapMs)
    local set = voices[name]
    if not Audio.enabled or not set then
        return
    end
    if minGapMs then
        local now = playdate.getCurrentTimeMilliseconds()
        if now - (lastMs[name] or -1000) < minGapMs then
            return
        end
        lastMs[name] = now
    end
    local i = nextVoice[name]
    nextVoice[name] = i % #set + 1
    set[i]:setVolume(KIT[name][2] * (volume or 1))
    set[i]:play(1, rate or 1)
end

-- Keep a looping bed going; call every frame while it should sound.
function Audio.loop(name, volume)
    local set = voices[name]
    if not Audio.enabled or not set then
        return
    end
    set[1]:setVolume(KIT[name][2] * (volume or 1))
    if not set[1]:isPlaying() then
        set[1]:play(0, 1)
    end
end

function Audio.stopLoop(name)
    local set = voices[name]
    if set and set[1]:isPlaying() then
        set[1]:stop()
    end
end

function Audio.stopLoops()
    Audio.stopLoop("whirr")
    Audio.stopLoop("roll")
end

function Audio.diceRattle(volume)
    Audio.play("rattle" .. math.random(1, 3), volume, 0.92 + math.random() * 0.16)
end

return Audio

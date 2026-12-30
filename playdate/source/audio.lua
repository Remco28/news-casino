-- Tactile synthesized casino audio using playdate.sound.synth (no external WAVs needed).

Audio = {}

local tickSynth = nil
local clackSynth = nil
local chimeSynth = nil
local lastTickMs = 0

function Audio.init()
    local snd = playdate.sound
    if not snd then
        return
    end
    tickSynth = snd.synth.new(snd.kWaveTriangle)
    tickSynth:setADSR(0.001, 0.025, 0.0, 0.01)
    tickSynth:setVolume(0.35)

    clackSynth = snd.synth.new(snd.kWaveNoise)
    clackSynth:setADSR(0.001, 0.04, 0.0, 0.01)
    clackSynth:setVolume(0.28)

    chimeSynth = snd.synth.new(snd.kWaveSine)
    chimeSynth:setADSR(0.005, 0.14, 0.15, 0.12)
    chimeSynth:setVolume(0.32)
end

-- Rate-limited mechanical peg click for Roulette and Slots.
function Audio.pegTick(pitchHz)
    if not tickSynth then
        return
    end
    local now = playdate.getCurrentTimeMilliseconds()
    if now - lastTickMs < 24 then
        return
    end
    lastTickMs = now
    tickSynth:playNote(pitchHz or 880, 0.7, 0.02)
end

function Audio.diceRattle()
    if not clackSynth then
        return
    end
    clackSynth:playNote(320 + math.random(0, 220), 0.65, 0.03)
end

function Audio.reelLock(index)
    if not tickSynth then
        return
    end
    local notes = { 330, 440, 587 }
    tickSynth:playNote(notes[index] or 440, 0.85, 0.045)
end

function Audio.winChime()
    if not chimeSynth then
        return
    end
    chimeSynth:playNote(587.33, 0.7, 0.09)
    playdate.timer.performAfterDelay(90, function()
        if chimeSynth then
            chimeSynth:playNote(880.0, 0.75, 0.14)
        end
    end)
end

function Audio.stampDone()
    if not clackSynth then
        return
    end
    clackSynth:playNote(180, 0.7, 0.04)
end

function Audio.uiBlip()
    if not tickSynth then
        return
    end
    tickSynth:playNote(660, 0.45, 0.015)
end

return Audio

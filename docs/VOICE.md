# Voice: calls, read-aloud, dictation

| Use | Speech to text | Text to speech |
|---|---|---|
| Dictation and read-aloud in Open WebUI | `cohere-transcribe-2.0-nano` (CPU) | `qwen3-tts` (GPU) |
| Live calls in the browser | the same, inside `voice-live` | the same, inside `voice-live` |

Qwen3-TTS copies the voice of a short recording, [the voice sample](#the-voice-sample), whatever voice name is asked for, and speaks other languages with it, too.
`zonos3-mini` offers 27 more voices for read-aloud and needs no sample.

**The setup is made for German.** `voice/serve.py` splits sentences by German rules and has its few fixed sentences in German and English.

## The voice sample

**The repository contains no recording. Without one, `qwen3-tts` doesn't start and calls stay silent.** It belongs at `~/speech-to-speech/thorsten.wav` on the GPU host: a WAV file of less than 10 s.
`voice/setup.sh` copies it there if you put it at `voice/thorsten.wav` first. Git ignores WAV files, so it isn't committed by accident.

- **The voice this was tested with:** a recording of 6.6 s from the German dataset [Thorsten-Voice](https://huggingface.co/datasets/Thorsten-Voice/TV-44kHz-Full) (CC0). Find the one whose text is `THORSTEN_TEXT` in [`tts/tts_common.py`](../tts/tts_common.py), and convert it: `ffmpeg -i recording.wav -ac 1 -ar 24000 voice/thorsten.wav`.
- **Your own voice or another one:** convert it the same way, and add what is said in it to the command of `qwen3-tts` in `llama-swap/config.yaml`: `--speaker-text "…"`. The words must match the recording. Only use a voice with the speaker's consent.
- **Record in a quiet room.** Background noise is copied, too, and is heard in every answer.

After changing only the file, unload the voice: `curl -X POST localhost:8080/api/models/unload/qwen3-tts`.

## How a live call works

1. Open WebUI opens a WebSocket to `voice-live` through the gateway. `voice-live` runs on the GPU host's CPU and is always loaded, because Open WebUI gives up after 15 s.
2. It detects when the caller stops speaking and has the sentence transcribed.
3. It has no language model of its own. `voice/serve.py` answers every sentence with the function call `generate_chat_completion`, which Open WebUI turns into a normal chat request with the chat's model and tools.
4. With the filter "Announce tool calls", the model says in one sentence what it looks up. That is spoken at once, while the tool works.
5. The whole answer is spoken, except code, links and emojis. Speaking interrupts it.

Silence before an answer: 2.4 s for small talk, about 8 s if Qwen4 has to load, about 10 s with a tool. More measurements: [MODELS.md](MODELS.md#live-voice-calls-v1realtime).

## Settings in Open WebUI

Under *Admin → Settings → Audio*, always with the gateway's address `https://llm.example.com/v1` and its key:

| Setting | Value |
|---|---|
| Speech to text | `cohere-transcribe-2.0-nano` |
| Text to speech | `qwen3-tts` |
| Realtime model | `voice-live` |
| Realtime, extra parameters | `{"transcription": {"model": "cohere-transcribe-2.0-nano", "language": "de"}}` prefers German, and English is still understood. Use your own language |

Keep the model name in the extra parameters, because the block replaces the default completely. Leave out `turn_detection`: it would replace the block that makes answering and interrupting work.

## The filter "Voice call answers"

[`openwebui/voice_call_answers.py`](../openwebui/voice_call_answers.py), for all models. In calls only, it

- asks the model for short answers without lists and headings, and
- lowers thinking from "high" to "low". "Off" stays off.

Without it, one test answer had 2,234 instead of 341 characters. Open WebUI's own voice prompt can't change the thinking level.
The filter leaves that prompt out and puts its rules next to the question, not into the system prompt. Otherwise, switching from writing to speaking makes the model read most of the chat again: 18 to 24 s instead of 5 to 7 s in a chat of 15,000 tokens.

The rules aren't followed strictly. Don't turn thinking off for calls: Qwen4 then uses tools less reliably.

## The filter "Announce tool calls"

[`voice/announce_tools.py`](../voice/announce_tools.py) bridges the silence while a tool works, for example with "Let me look up what's in your calendar tomorrow." The sentence comes from the model, nothing is canned.
Use it for [an extra entry](OPEN-WEBUI.md#an-entry-for-calls).

- It adds the sentence to every tool as a required parameter, and one rule about it to the system prompt. Asking for it only in the system prompt didn't work: Qwen4 wrote it before 3 of 18 first tool calls. With the parameter it did so in 21 of 21 answers that used a tool.
- **In calls:** Open WebUI 0.14.3 gives the voice only finished answers. The filter therefore puts the sentence into the voice transcript of the running answer. The browser sends that to `voice-live`, and `serve.py` speaks it. An Open WebUI update can break this. Then calls are silent during tools again, and nothing else changes.
- **In typed chats** Open WebUI shows it on the running tool call.
- Only the first sentence of an answer is spoken.
- **One entry for everyone:** the entry can have a terminal that only some people may use. Open WebUI leaves out tools an account may not use, but it refuses a whole scheduled task because of the terminal. The filter leaves the terminal out in that case.

**Sub-agents** work in the background, and Open WebUI answers their report in the chat by itself. `voice-live` speaks that answer, too, if the call is still on.

## The voice hang

**What happens:** now and then the graphics card stops fetching work, mostly when the voice and Qwen4 start within a second of each other. The card shows about 99% load at only 45 to 60 W, and nothing is written or spoken.

**What handles it:**

| After | What |
|---|---|
| 2.5 s, then about every second | `tts/zonos_gateway.py` opens the card briefly, which makes the driver hand out the queues again |
| 20 s | llama-swap stops the voice (`requestTimeout: 20`) and the gateway asks once more, about 34 s in total |

**By hand**, if everything is stuck: `curl -X POST localhost:8080/api/models/unload/qwen3-tts-engine` on the GPU host.

**Log:** `~/tts/stuck.log`. An entry only means that a sentence was slow. A real hang shows high load with low power.

The cause is not proven. The investigation is in [FINDINGS.md, section 12](FINDINGS.md#12-the-voice-and-qwen4-hang-together-on-the-gpu).

## Known limits

- A lone "Stop!" is often missed, because speech detection needs 384 ms. Saying it twice works. A more sensitive setting lets more noise through.
- A cough or a stray word counts as a sentence and replaces the open question.
- The voice waits while a model that needs the whole GPU is working.
- Two calls at once.

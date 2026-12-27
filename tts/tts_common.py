"""Shared helpers for the OpenAI-compatible TTS gateway (ZONOS and Qwen3-TTS). Stdlib only.

- OPENAI_VOICES: OpenAI voice names -> gender, so clients configured for OpenAI work unchanged
- detect_language(): cheap script + stopword detector for choosing a voice/engine per request
- spell_units(): "-4 °C" -> "minus 4 Grad", for Qwen3-TTS
- split_text(): sentence-aware chunking for engines with a maximum utterance length
- encode(): 16-bit mono PCM -> wav / pcm / mp3 / opus / aac / flac (ffmpeg), with speed via atempo
"""
from __future__ import annotations

import io
import re
import subprocess
import wave

# OpenAI TTS voices (tts-1, tts-1-hd, gpt-4o-mini-tts) and the gender they are perceived as.
OPENAI_VOICES: dict[str, str] = {
    "alloy": "f", "ash": "m", "ballad": "m", "coral": "f", "echo": "m", "fable": "m",
    "nova": "f", "onyx": "m", "sage": "f", "shimmer": "f", "verse": "m", "marin": "f", "cedar": "m",
}

FORMATS = {
    "wav": "audio/wav", "pcm": "audio/pcm", "mp3": "audio/mpeg",
    "opus": "audio/ogg", "aac": "audio/aac", "flac": "audio/flac",
}

# What the default voice sample says (from Thorsten-Voice/TV-44kHz-Full, CC0). For another sample use --speaker-text.
THORSTEN_TEXT = "Olaf Thiele war ebenfalls Teil unserer kleinen TTS Gemeinschaft und hat mich sehr mit Rechenleistung unterstützt."
# Qwen3-TTS garbles these ("-4 °C" became "vier Doktrés"); plain numbers, times and prices are fine.
UNITS = [(r"(?<=°)(C?)\s*/\s*(?=[-−–]?\d)", r"\1, ", r"\1, "), (r"(?<![\w\d])[-−–](?=\d)", "minus ", "minus "), (r"\s*°\s*C\b", " Grad", " degrees"), (r"\s*°\s*F\b", " Grad Fahrenheit", " degrees Fahrenheit"), (r"\s*°", " Grad", " degrees"),
         (r"(?<=\d)\s*km/h\b", " Kilometer pro Stunde", " kilometers per hour"), (r"(?<=\d)\s*m/s\b", " Meter pro Sekunde", " meters per second"),
         (r"(?<=\d)\s*km\b", " Kilometer", " kilometers"), (r"(?<=\d)\s*cm\b", " Zentimeter", " centimeters"), (r"(?<=\d)\s*mm\b", " Millimeter", " millimeters"),
         (r"(?<=\d)\s*kg\b", " Kilogramm", " kilograms"), (r"(?<=\d)\s*GB\b", " Gigabyte", " gigabytes"), (r"(?<=\d)\s*%", " Prozent", " percent"),
         (r"\bz\.\s?B\.", "zum Beispiel", "for example"), (r"\s&\s", " und ", " and "), (r"(?<=\d)\s*[-–]\s*(?=\d+ )", " bis ", " to ")]

_STOPWORDS = {
    # A tie goes to the first language. en/de also list everyday spoken words: live voice calls send one short sentence at a time ("Hallo! Mir geht es gut.")
    "de": "der die das in meinem meiner meinen deinem deiner deinen einem einen einer steht und ist nicht ein eine zu mit auf für sich von dem den des auch wird es ich du wir ihr er sie mir "
          "dir mich dich mein dein wie was wo wann warum hier hallo hey ja nein danke bitte gerne gern gut geht klar natürlich "
          "kann kannst habe hast sind bin heute morgen moment guten tschüss leid tut dass aber oder noch im am "
          "hat haben war waren sehr mehr etwa rund als nach bei wenn dann nur schon kein keine welche",
    "en": "the and is one moment tell are was of to in that it for with this on you not be have i i'm it's we my your what how here there "
          "hi hello hey yes okay sure thanks thank please sorry good great well doing let me can do about today am has had was were more very just would could",
    "fr": "le la les et est des une un du que pas pour dans qui sur avec ce sont",
    "es": "el los las y es que una por con para del no se como más está son",
    "it": "il lo gli e è che di una per con non sono della del come più anche",
    "pt": "o os as e é que uma por com para não do da dos como mais são",
    "nl": "de het een en is van niet dat op met voor zijn er ook wordt naar",
    "pl": "i w nie na się jest z do że to o jak co ale są dla",
    "cs": "a je se na že to v s z do jako ale jsou pro by",
    "sv": "och är att det som en på för med inte av till har om",
    "da": "og er at det som en på for med ikke af til har om den",
    "no": "og er at det som en på for med ikke av til har om ikkje",
    "fi": "ja on ei se että oli kun mutta niin myös ovat tai",
    "hu": "a az és hogy nem is egy van meg már csak de",
    "ro": "și este în nu că o un pe cu de la mai sunt pentru",
    "tr": "ve bir bu da de için ile çok daha olarak ama gibi",
    "id": "dan yang di ini itu dengan untuk tidak dari ada dalam akan",
    "vi": "và là của có không được cho này những một các người",
}
_STOP = {lang: set(words.split()) for lang, words in _STOPWORDS.items()}


def detect_language(text: str, default: str = "en") -> str:
    """Return an ISO 639-1 code. Script-based for non-Latin text, stopword vote for Latin text."""
    sample = text[:2000]
    counts = {
        "ru": len(re.findall(r"[\u0400-\u04FF]", sample)),
        "el": len(re.findall(r"[\u0370-\u03FF]", sample)),
        "ar": len(re.findall(r"[\u0600-\u06FF]", sample)),
        "hi": len(re.findall(r"[\u0900-\u097F]", sample)),
        "ja": len(re.findall(r"[\u3040-\u30FF]", sample)),
        "ko": len(re.findall(r"[\uAC00-\uD7AF]", sample)),
        "zh": len(re.findall(r"[\u4E00-\u9FFF]", sample)),
    }
    script, n = max(counts.items(), key=lambda kv: kv[1])
    if n > len(sample) * 0.15:
        if script == "ru" and re.search(r"[їєіґ]", sample, re.I):
            return "uk"
        if script == "zh" and counts["ja"] > 0:
            return "ja"
        return script
    words = re.findall(r"[^\W\d_]+(?:'[a-z]+)?", sample.lower())
    if not words:
        return default
    scores = {lang: sum(w in stop for w in words) for lang, stop in _STOP.items()}
    best = max(scores, key=scores.get)
    if scores[best] >= 2:
        return best
    # one hit is enough in a very short text if no other language matches ("Hallo!", "Gerne!")
    if scores[best] == 1 and len(words) <= 4 and sum(v == 1 for v in scores.values()) == 1:
        return best
    return "de" if re.search(r"[äöüß]", sample.lower()) else default


def spell_units(text: str, lang: str) -> str:
    """German or English words for signs and units; other languages stay as they are."""
    for pattern, de, en in UNITS if lang in ("de", "en") else []:
        text = re.sub(pattern, de if lang == "de" else en, text)
    return text


def split_text(text: str, max_chars: int) -> list[str]:
    """Split into chunks of at most max_chars, at sentence ends, else clause ends, else spaces."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return [text] if text else []
    sentences = re.split(r"(?<=[.!?…。！？])\s+", text)
    pieces: list[str] = []
    for s in sentences:
        while len(s) > max_chars:  # very long sentence: cut at a comma/semicolon, else a space
            cut = max(s.rfind(sep, 0, max_chars) for sep in (", ", "; ", ": ", " – ", " - "))
            if cut < max_chars // 3:
                cut = s.rfind(" ", 0, max_chars)
            if cut <= 0:
                cut = max_chars
            pieces.append(s[: cut + 1].strip())
            s = s[cut + 1 :].strip()
        if s:
            pieces.append(s)
    chunks: list[str] = []
    cur = ""
    for p in pieces:
        if cur and len(cur) + 1 + len(p) > max_chars:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur} {p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def wav_to_pcm(data: bytes) -> tuple[bytes, int, int, int]:
    """Return (frames, sample_rate, channels, sample_width) of a WAV byte string."""
    with wave.open(io.BytesIO(data)) as w:
        return w.readframes(w.getnframes()), w.getframerate(), w.getnchannels(), w.getsampwidth()


def pcm_to_wav(frames: bytes, rate: int, channels: int = 1, width: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


def silence(rate: int, seconds: float, channels: int = 1, width: int = 2) -> bytes:
    return b"\x00" * (int(rate * seconds) * channels * width)


def encode(frames: bytes, rate: int, fmt: str, speed: float = 1.0, channels: int = 1, width: int = 2) -> bytes:
    """Encode 16-bit PCM to the requested OpenAI response_format. speed != 1 is applied with ffmpeg atempo."""
    fmt = fmt if fmt in FORMATS else "mp3"
    speed = min(max(float(speed or 1.0), 0.25), 4.0)
    if fmt in ("wav", "pcm") and abs(speed - 1.0) < 1e-3:
        return frames if fmt == "pcm" else pcm_to_wav(frames, rate, channels, width)
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0"]
    if abs(speed - 1.0) >= 1e-3:
        filters, s = [], speed
        while s > 2.0:
            filters.append("atempo=2.0"); s /= 2.0
        while s < 0.5:
            filters.append("atempo=0.5"); s /= 0.5
        filters.append(f"atempo={s:.4f}")
        args += ["-filter:a", ",".join(filters)]
    args += {
        "wav": ["-f", "wav"], "pcm": ["-f", "s16le"],
        "mp3": ["-c:a", "libmp3lame", "-q:a", "4", "-f", "mp3"],
        "opus": ["-c:a", "libopus", "-b:a", "64k", "-f", "ogg"],
        "aac": ["-c:a", "aac", "-b:a", "128k", "-f", "adts"],
        "flac": ["-c:a", "flac", "-f", "flac"],
    }[fmt]
    args.append("pipe:1")
    out = subprocess.run(args, input=frames, capture_output=True, check=True)
    return out.stdout

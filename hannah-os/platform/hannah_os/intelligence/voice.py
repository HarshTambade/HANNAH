"""Offline speech: whisper.cpp for speech to text, Piper for text to speech.

Nothing leaves the computer. Both tools are optional; when a binary or its
model isn't installed, the call says exactly which one is missing and how to
point HANNAH at it. Paths come from the `voice` section of the Intelligence
configuration:

    {"intelligence": {"voice": {
        "whisper": {"binary": "/usr/local/bin/whisper-cli", "model": "~/models/ggml-base.en.bin", "language": "auto"},
        "piper":   {"binary": "/usr/bin/piper", "model": "~/models/en_US-lessac-medium.onnx"}
    }}}

Without a configured binary, `whisper-cli` (whisper.cpp's current name),
`whisper-cpp` and `piper` are looked up on PATH. whisper.cpp's older `main`
binary is used only when configured by path, since a program called "main"
on PATH could be anything.

Every command is an argument vector (never a shell). Audio and text are
passed through private temporary files (mode 0600, in a fresh 0700 folder)
that are removed when the call ends, whatever happens.
"""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import tempfile
from typing import Callable, Optional

MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_TEXT = 2000
TIMEOUT = 300.0
LANGUAGE = r"auto|[a-z]{2,3}"


class VoiceError(Exception):
    def __init__(self, message: str, code: str = "failed"):
        super().__init__(message)
        self.code = code


def _section(config: Optional[dict], name: str) -> dict:
    voice = (config or {}).get("voice") or {}
    section = voice.get(name) if isinstance(voice, dict) else None
    return section if isinstance(section, dict) else {}


def _configured_path(value, what: str) -> Optional[str]:
    if not value:
        return None
    if not isinstance(value, str):
        raise VoiceError(f"{what} must be a path.", "unavailable")
    path = os.path.expanduser(value)
    if not os.path.isabs(path):
        raise VoiceError(f"{what} must be an absolute path (it is {value!r}).", "unavailable")
    return path


class Voice:
    def __init__(self, config: Optional[dict] = None, which: Callable[[str], Optional[str]] = shutil.which,
                 run=subprocess.run, timeout: float = TIMEOUT):
        self.config = config or {}
        self.which = which
        self.run = run
        self.timeout = timeout

    # --- what's installed -------------------------------------------------------------

    def _binary(self, section: str, names: tuple, what: str) -> str:
        configured = _configured_path(_section(self.config, section).get("binary"), f"voice.{section}.binary")
        if configured:
            if not (os.path.isfile(configured) and os.access(configured, os.X_OK)):
                raise VoiceError(f"{what} isn't installed at {configured} (voice.{section}.binary).", "unavailable")
            return configured
        for name in names:
            found = self.which(name)
            if found:
                return found
        raise VoiceError(f"{what} isn't installed: none of {', '.join(names)} is on PATH. Install it, or set "
                         f"intelligence.voice.{section}.binary to its path.", "unavailable")

    def _model(self, section: str, what: str) -> str:
        model = _configured_path(_section(self.config, section).get("model"), f"voice.{section}.model")
        if not model:
            raise VoiceError(f"No {what} model is set; download one and set intelligence.voice.{section}.model to its path.",
                             "unavailable")
        if not os.path.isfile(model):
            raise VoiceError(f"The {what} model isn't at {model} (intelligence.voice.{section}.model).", "unavailable")
        return model

    def status(self) -> dict:
        out = {}
        for key, check in (("speechToText", lambda: (self._binary("whisper", ("whisper-cli", "whisper-cpp"), "whisper.cpp"),
                                                       self._model("whisper", "whisper.cpp"))),
                           ("textToSpeech", lambda: (self._binary("piper", ("piper",), "Piper"), self._model("piper", "Piper voice")))):
            try:
                binary, model = check()
                out[key] = {"available": True, "binary": binary, "model": model}
            except VoiceError as error:
                out[key] = {"available": False, "reason": str(error)}
        return out

    # --- running -------------------------------------------------------------------------

    def _exec(self, argv, what: str, stdin: Optional[str] = None) -> subprocess.CompletedProcess:
        try:
            done = self.run(argv, shell=False, input=stdin, capture_output=True, text=True, timeout=self.timeout, check=False)
        except subprocess.TimeoutExpired:
            raise VoiceError(f"{what} took longer than {self.timeout:.0f} seconds and was stopped.") from None
        except OSError as error:
            raise VoiceError(f"{what} couldn't be started: {error.strerror or error}.", "unavailable") from None
        if done.returncode != 0:
            detail = " ".join((done.stderr or done.stdout or "").strip().splitlines()[-2:])
            raise VoiceError(f"{what} failed (exit status {done.returncode})" + (f": {detail[-300:]}" if detail else "."))
        return done

    def transcribe(self, path: Optional[str] = None, audio: Optional[str] = None, language: Optional[str] = None) -> dict:
        """Speech to text from a 16 kHz WAV file: a path, or base64 `audio`."""
        if bool(path) == bool(audio):
            raise VoiceError("Give either path (a WAV file) or audio (base64 WAV).", "bad-request")
        language = language or _section(self.config, "whisper").get("language") or "auto"
        if not isinstance(language, str) or not re.fullmatch(LANGUAGE, language):
            raise VoiceError("language must be auto or a 2-3 letter language code.", "bad-request")
        binary = self._binary("whisper", ("whisper-cli", "whisper-cpp"), "whisper.cpp")
        model = self._model("whisper", "whisper.cpp")
        if path is not None:
            if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
                raise VoiceError("path must be an absolute path.", "bad-request")
            if not os.path.isfile(path):
                raise VoiceError(f"{path} isn't a file.", "bad-request")
            if os.path.getsize(path) > MAX_AUDIO_BYTES:
                raise VoiceError("The recording is larger than 25 MB.", "bad-request")
        else:
            try:
                raw = base64.b64decode(audio, validate=True)
            except (ValueError, TypeError):
                raise VoiceError("audio must be base64.", "bad-request") from None
            if len(raw) > MAX_AUDIO_BYTES:
                raise VoiceError("The recording is larger than 25 MB.", "bad-request")
        work = tempfile.mkdtemp(prefix="hannah-voice-")
        try:
            os.chmod(work, 0o700)
            if path is None:
                path = os.path.join(work, "input.wav")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
            base = os.path.join(work, "transcript")
            argv = [binary, "-m", model, "-f", path, "-l", language, "-nt", "-np", "-otxt", "-of", base]
            done = self._exec(argv, "whisper.cpp")
            try:
                with open(base + ".txt", encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                text = done.stdout or ""
            text = " ".join(line.strip() for line in text.splitlines() if line.strip())
            return {"text": text, "language": language, "engine": "whisper.cpp", "model": os.path.basename(model)}
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def speak(self, text: str, output: Optional[str] = None) -> dict:
        """Text to speech as a WAV: base64 in the answer, or written to `output` (an absolute path ending in .wav)."""
        if not isinstance(text, str) or not text.strip():
            raise VoiceError("Give the text to speak.", "bad-request")
        if len(text) > MAX_TEXT:
            raise VoiceError(f"The text is too long ({MAX_TEXT} characters at most).", "bad-request")
        if output is not None:
            if not isinstance(output, str) or not os.path.isabs(output) or not output.endswith(".wav") or "\0" in output:
                raise VoiceError("output must be an absolute path ending in .wav.", "bad-request")
            if os.path.lexists(output):
                raise VoiceError(f"{output} already exists; it isn't overwritten.", "bad-request")
        binary = self._binary("piper", ("piper",), "Piper")
        model = self._model("piper", "Piper voice")
        work = tempfile.mkdtemp(prefix="hannah-voice-")
        try:
            os.chmod(work, 0o700)
            wav = os.path.join(work, "speech.wav")
            self._exec([binary, "--model", model, "--output_file", wav], "Piper", stdin=" ".join(text.split()) + "\n")
            try:
                with open(wav, "rb") as handle:
                    data = handle.read(MAX_AUDIO_BYTES + 1)
            except OSError:
                raise VoiceError("Piper finished but wrote no audio.") from None
            if not data:
                raise VoiceError("Piper finished but wrote no audio.")
            if len(data) > MAX_AUDIO_BYTES:
                raise VoiceError("The speech is longer than 25 MB of audio.")
            if output is not None:
                fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                return {"path": output, "bytes": len(data), "format": "wav", "engine": "piper"}
            return {"audio": base64.b64encode(data).decode("ascii"), "bytes": len(data), "format": "wav", "engine": "piper"}
        finally:
            shutil.rmtree(work, ignore_errors=True)

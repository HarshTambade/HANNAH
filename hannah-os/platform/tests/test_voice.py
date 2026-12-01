"""Offline voice with fake whisper.cpp and Piper binaries (small scripts that behave like the real ones)."""
import base64
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

from fakes import Env
from hannah_os import cli, rpc
from hannah_os.intelligence.server import handlers
from hannah_os.intelligence.voice import Voice, VoiceError

# whisper-cli -m MODEL -f WAV -l LANG -nt -np -otxt -of BASE  -> writes BASE.txt; records its argv.
FAKE_WHISPER = """#!/bin/sh
printf '%s\\n' "$@" > "{log}"
while [ $# -gt 0 ]; do
  case "$1" in
    -of) shift; out="$1" ;;
    -f) shift; in="$1" ;;
  esac
  shift
done
[ -f "$in" ] || {{ echo "no input" >&2; exit 3; }}
echo "$in" > "{log}.input"
printf ' check disk space\\n every morning\\n' > "$out.txt"
"""
# piper --model MODEL --output_file WAV  (text on stdin)
FAKE_PIPER = """#!/bin/sh
printf '%s\\n' "$@" > "{log}"
cat > "{log}.stdin"
while [ $# -gt 0 ]; do
  case "$1" in --output_file) shift; out="$1" ;; esac
  shift
done
echo "$out" > "{log}.output"
printf 'RIFF....WAVEfake' > "$out"
"""
FAILING = "#!/bin/sh\necho 'model file is corrupt' >&2\nexit 2\n"


class VoiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.whisper_log = os.path.join(self.tmp, "whisper.log")
        self.piper_log = os.path.join(self.tmp, "piper.log")
        self.whisper = self.script("whisper-cli", FAKE_WHISPER.format(log=self.whisper_log))
        self.piper = self.script("piper", FAKE_PIPER.format(log=self.piper_log))
        self.models = {}
        for name in ("ggml-base.en.bin", "voice.onnx"):
            self.models[name] = os.path.join(self.tmp, name)
            open(self.models[name], "w").close()
        self.wav = os.path.join(self.tmp, "hello.wav")
        with open(self.wav, "wb") as handle:
            handle.write(b"RIFF....WAVE")
        self.tempdir = os.path.join(self.tmp, "scratch")
        os.makedirs(self.tempdir)
        patcher = mock.patch("tempfile.tempdir", self.tempdir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def script(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as handle:
            handle.write(body)
        os.chmod(path, 0o755)
        return path

    def voice(self, whisper=None, piper=None, which=None):
        config = {"voice": {"whisper": {"model": self.models["ggml-base.en.bin"], "language": "en", **(whisper or {})},
                            "piper": {"model": self.models["voice.onnx"], **(piper or {})}}}
        return Voice(config, which=which or (lambda name: os.path.join(self.bin, name) if os.path.exists(os.path.join(self.bin, name)) else None))

    def assert_cleaned_up(self):
        self.assertEqual(os.listdir(self.tempdir), [])

    def test_transcribe_a_file_and_base64_audio(self):
        result = self.voice().transcribe(path=self.wav)
        self.assertEqual(result["text"], "check disk space every morning")
        with open(self.whisper_log) as handle:
            argv = handle.read().split("\n")
        self.assertEqual(argv[:8], ["-m", self.models["ggml-base.en.bin"], "-f", self.wav, "-l", "en", "-nt", "-np"])
        self.assert_cleaned_up()
        audio = base64.b64encode(b"RIFF....WAVE").decode()
        self.assertEqual(self.voice().transcribe(audio=audio, language="de")["language"], "de")
        with open(self.whisper_log + ".input") as handle:
            self.assertTrue(handle.read().strip().startswith(self.tempdir))      # a private temp copy...
        self.assert_cleaned_up()                                                # ...removed afterwards

    def test_speak_returns_wav_or_writes_it(self):
        result = self.voice().speak("Your disk is 40% full; nothing to do.")
        self.assertEqual(base64.b64decode(result["audio"]), b"RIFF....WAVEfake")
        with open(self.piper_log + ".stdin") as handle:
            self.assertEqual(handle.read(), "Your disk is 40% full; nothing to do.\n")   # text on stdin, never argv
        with open(self.piper_log) as handle:
            self.assertEqual(handle.read().split("\n")[:2], ["--model", self.models["voice.onnx"]])
        self.assert_cleaned_up()
        target = os.path.join(self.tmp, "out.wav")
        self.assertEqual(self.voice().speak("hi", output=target)["path"], target)
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"RIFF....WAVEfake")
        with self.assertRaises(VoiceError):
            self.voice().speak("hi", output=target)                            # never overwritten
        self.assert_cleaned_up()

    def test_missing_binaries_and_models_are_reported_clearly(self):
        nothing = self.voice(which=lambda name: None)
        with self.assertRaises(VoiceError) as caught:
            nothing.transcribe(path=self.wav)
        self.assertEqual(caught.exception.code, "unavailable")
        self.assertIn("whisper.cpp isn't installed: none of whisper-cli, whisper-cpp is on PATH", str(caught.exception))
        with self.assertRaises(VoiceError) as caught:
            nothing.speak("hi")
        self.assertIn("Piper isn't installed", str(caught.exception))
        status = nothing.status()
        self.assertFalse(status["speechToText"]["available"])
        self.assertFalse(status["textToSpeech"]["available"])
        with self.assertRaises(VoiceError) as caught:
            self.voice(whisper={"model": os.path.join(self.tmp, "absent.bin")}).transcribe(path=self.wav)
        self.assertIn("model isn't at", str(caught.exception))
        with self.assertRaises(VoiceError) as caught:
            Voice({}, which=lambda name: self.piper).speak("hi")
        self.assertIn("No Piper voice model is set", str(caught.exception))
        with self.assertRaises(VoiceError) as caught:
            self.voice(whisper={"binary": os.path.join(self.tmp, "main")}).transcribe(path=self.wav)
        self.assertIn("isn't installed at", str(caught.exception))
        self.assertTrue(self.voice().status()["speechToText"]["available"])

    def test_the_old_main_binary_works_when_configured_and_failures_are_reported(self):
        main = self.script("main", FAKE_WHISPER.format(log=self.whisper_log))
        self.assertEqual(self.voice(whisper={"binary": main}, which=lambda name: None).transcribe(path=self.wav)["text"],
                         "check disk space every morning")
        broken = self.script("broken", FAILING)
        with self.assertRaises(VoiceError) as caught:
            self.voice(whisper={"binary": broken}).transcribe(path=self.wav)
        self.assertIn("model file is corrupt", str(caught.exception))
        self.assert_cleaned_up()
        for bad in ({"path": "relative.wav"}, {"audio": "%%%"}, {}, {"path": self.wav, "audio": "AAAA"}):
            with self.assertRaises(VoiceError):
                self.voice().transcribe(**bad)
        with self.assertRaises(VoiceError):
            self.voice().transcribe(path=self.wav, language="en; rm")
        with self.assertRaises(VoiceError):
            self.voice().speak("x" * 3000)

    def test_service_methods_and_cli(self):
        env = Env()
        try:
            env.intelligence.voice = self.voice()
            table = handlers(env.intelligence, env.memory)
            ctx = rpc.Context(peer=rpc.PeerCredentials(os.getuid(), os.getgid(), os.getpid()), server=None)
            self.assertEqual(table["intelligence.transcribe"](ctx, {"path": self.wav})["text"], "check disk space every morning")
            self.assertIn("audio", table["intelligence.speak"](ctx, {"text": "hello"}))
            env.intelligence.voice = self.voice(which=lambda name: None)
            with self.assertRaises(rpc.RpcError) as caught:
                table["intelligence.speak"](ctx, {"text": "hello"})
            self.assertEqual(caught.exception.code, "unavailable")
            env.intelligence.voice = self.voice()
            out = io.StringIO()
            backend = cli.Backend(os.path.join(env.tmp, "none.sock"), in_process=lambda: env.intelligence)
            self.assertEqual(cli.main(["voice", "transcribe", self.wav], out=out, backend=backend), 0)
            self.assertEqual(out.getvalue().strip(), "check disk space every morning")
            self.assertFalse(env.intelligence.hello()["voice"]["speechToText"].get("reason"))
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()

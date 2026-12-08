"""Normalize local microphone recordings for voice enrollment."""
import io
import wave
from pathlib import Path

from . import export
from .audio_tool import speech_seconds
from .store import Problem


# Keep the existing environment name so previously configured Beijing Keys remain usable.
UPLOAD_ENV = "BAILIAN_MEDIA_UPLOAD_KEY"
FORMATS = {".wav": "wav", ".mp3": "mp3", ".m4a": "mov", ".webm": "matroska"}


def wav_excerpt(data, seconds):
    """Keep the original PCM encoding and limit the actual frames sent to Wan."""
    out = io.BytesIO()
    try:
        with wave.open(io.BytesIO(data), "rb") as src:
            rate = src.getframerate()
            if src.getnframes() < rate:
                raise Problem("万相音色样音需要至少 1 秒清晰人声。")
            count = min(src.getnframes(), int(rate * seconds))
            frames = src.readframes(count)
            if len(frames) != count * src.getsampwidth() * src.getnchannels():
                raise Problem("音色样音不完整，请重新提供样音。")
            with wave.open(out, "wb") as dest:
                dest.setparams(src.getparams())
                dest.writeframes(frames)
    except (wave.Error, EOFError) as exc:
        raise Problem("音色样音需要可读取的 WAV 录音。") from exc
    return out.getvalue()


def decode_recording(source, filename, dest, max_seconds):
    fmt = FORMATS.get(Path(filename).suffix.lower())
    if not fmt:
        raise Problem("请选择 WAV、MP3、M4A 或 WebM 录音。")
    exe = export.ffmpeg()
    if not exe:
        raise Problem("导入录音需要 FFmpeg，请运行 setup.cmd 安装导出组件。")
    # Read a little beyond the limit so overlong recordings can be rejected without a full decode.
    proc = export.command([exe, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                           "-f", fmt, "-i", str(source), "-map", "0:a:0", "-vn", "-t", str(max_seconds + 1),
                           "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(dest)], check=False)
    if proc.returncode:
        raise Problem("无法读取这段录音，请检查文件中是否含有可播放的人声。")
    return speech_seconds(dest)

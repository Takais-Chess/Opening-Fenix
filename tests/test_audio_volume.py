import array
import os
import tempfile
from types import SimpleNamespace
import wave

import pytest

from opening_fenix.core.utils import AUDIO_VOLUME_CURVE_EXPONENT, volume_percent_to_gain
from opening_fenix.creator.creator_window import CreatorWindow
from opening_fenix.gui.main_window import MainWindow, _WinAsyncSoundEffect


def test_volume_percent_to_gain_curve_and_bounds():
    assert AUDIO_VOLUME_CURVE_EXPONENT == 2.0
    assert volume_percent_to_gain(0) == 0.0
    assert volume_percent_to_gain(-15) == 0.0
    assert volume_percent_to_gain(100) == 1.0
    assert volume_percent_to_gain(150) == 1.0
    assert volume_percent_to_gain(None) == 1.0
    assert volume_percent_to_gain("not-a-number") == 1.0

    assert volume_percent_to_gain(50) == pytest.approx(0.25)
    assert volume_percent_to_gain(25) == pytest.approx(0.0625)
    assert volume_percent_to_gain(10) == pytest.approx(0.01)
    assert volume_percent_to_gain(5) == pytest.approx(0.0025)
    assert volume_percent_to_gain(1) == pytest.approx(0.0001)

    gains = [volume_percent_to_gain(p) for p in range(101)]
    assert all(gains[i] < gains[i + 1] for i in range(100))


def test_win_async_sound_effect_versioned_cache_and_quiet_precision(tmp_path, monkeypatch):
    src_wav = tmp_path / "source_move.wav"
    input_samples = array.array("h", [20000, -20000, 10000, -10000])
    with wave.open(str(src_wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(input_samples.tobytes())

    cache_dir = tmp_path / "opening_fenix_sounds"
    cache_dir.mkdir(parents=True, exist_ok=True)
    legacy_wav = cache_dir / "move_5.wav"
    legacy_wav.write_bytes(b"LEGACY_LINEAR_CACHE")

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    saved_cache = dict(_WinAsyncSoundEffect._scaled_file_cache)
    _WinAsyncSoundEffect._scaled_file_cache.clear()
    try:
        gain_5pct = volume_percent_to_gain(5)
        eff = _WinAsyncSoundEffect("move", str(src_wav), gain_5pct)

        assert eff._active_path != ""
        assert os.path.basename(eff._active_path) == "move_v2_g25.wav"
        assert os.path.abspath(eff._active_path) != os.path.abspath(legacy_wav)

        with wave.open(eff._active_path, "rb") as r:
            scaled_samples = array.array("h")
            scaled_samples.frombytes(r.readframes(r.getnframes()))
        assert list(scaled_samples) == [50, -50, 25, -25]

        eff.setVolume(0.0)
        assert eff._active_path == ""

        eff.setVolume(1.0)
        assert eff._active_path == str(src_wav)
    finally:
        _WinAsyncSoundEffect._scaled_file_cache.clear()
        _WinAsyncSoundEffect._scaled_file_cache.update(saved_cache)


def test_set_master_volume_uses_perceptual_gain():
    class DummySound:
        def __init__(self):
            self.volumes = []

        def setVolume(self, vol):
            self.volumes.append(vol)

    trainer_sound = DummySound()
    creator_sound = DummySound()
    trainer_dummy = SimpleNamespace(sounds={"move": trainer_sound})
    creator_dummy = SimpleNamespace(sounds={"move": creator_sound})

    MainWindow.set_master_volume(trainer_dummy, 50)
    MainWindow.set_master_volume(trainer_dummy, 10)
    CreatorWindow.set_master_volume(creator_dummy, 50)
    CreatorWindow.set_master_volume(creator_dummy, 10)

    assert trainer_sound.volumes == [pytest.approx(0.25), pytest.approx(0.01)]
    assert creator_sound.volumes == [pytest.approx(0.25), pytest.approx(0.01)]

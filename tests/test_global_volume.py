"""Global master volume scaling and Ctrl+Alt floating volume bar."""

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QKeyEvent, QWheelEvent
from PyQt6.QtWidgets import QWidget

from gridplayer.player.manager import Context
from gridplayer.player.managers.global_volume import GlobalVolumeManager
from gridplayer.settings import Settings
from gridplayer.widgets.video_block_audio import AudioControl


def _make_audio_block(volume=0.8, global_volume=1.0, initialized=True):
    ctx = Context()
    ctx.global_volume = global_volume

    block = SimpleNamespace(
        _ctx=ctx,
        is_video_initialized=initialized,
        video_params=SimpleNamespace(volume=volume, is_muted=False),
        video_driver=Mock(),
        volume_change=Mock(),
        is_muted_change=Mock(),
    )
    return block, AudioControl(block)


def _wheel_event(angle_y, modifiers, timestamp=1000):
    return QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, 0),
        QPoint(0, angle_y),
        Qt.MouseButton.NoButton,
        modifiers,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_audio_set_volume_scales_by_global_volume_without_changing_video_volume():
    block, audio = _make_audio_block(volume=0.8, global_volume=0.5)

    audio.set_volume(0.8)

    assert block.video_params.volume == 0.8
    block.video_driver.audio_set_volume.assert_called_once_with(0.4)
    block.volume_change.emit.assert_called_once_with(0.8)


def test_apply_global_volume_updates_driver_only():
    block, audio = _make_audio_block(volume=0.6, global_volume=1.0)

    block._ctx.global_volume = 0.25
    audio.apply_global_volume()

    assert block.video_params.volume == 0.6
    block.video_driver.audio_set_volume.assert_called_once_with(0.15)
    block.volume_change.emit.assert_not_called()


def test_apply_global_volume_skips_uninitialized_video():
    block, audio = _make_audio_block(volume=0.6, global_volume=0.5, initialized=False)

    audio.apply_global_volume()

    block.video_driver.audio_set_volume.assert_not_called()


def test_ctrl_alt_shows_overlay_and_wheel_adjusts_global_volume():
    Settings().reset("player/global_volume")
    parent = QWidget()
    parent.resize(800, 600)
    parent.show()

    ctx = Context()
    manager = GlobalVolumeManager(context=ctx, parent=parent)

    emitted = []
    manager.global_volume_changed.connect(emitted.append)

    try:
        assert manager.get_volume() == 1.0
        assert ctx.global_volume == 1.0

        # Holding Ctrl+Alt shows the global volume bar without consuming the key event
        press = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_Alt,
            Qt.KeyboardModifier.ControlModifier,
        )
        assert manager.eventFilter(parent, press) is False
        assert manager._overlay is not None
        assert manager._overlay.isVisible()

        # Wheel down with Ctrl+Alt decreases global volume and consumes the event
        wheel_down = _wheel_event(
            -120,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
            timestamp=1000,
        )
        assert manager.eventFilter(parent, wheel_down) is True
        assert manager.get_volume() == 0.95
        assert ctx.global_volume == 0.95
        assert Settings().get("player/global_volume") == 0.95
        assert emitted == [0.95]

        # Wheel up with Ctrl+Alt increases global volume back to 1.0
        wheel_up = _wheel_event(
            120,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
            timestamp=1100,
        )
        assert manager.eventFilter(parent, wheel_up) is True
        assert manager.get_volume() == 1.0
        assert emitted == [0.95, 1.0]

        # Plain wheel without Ctrl+Alt is not consumed
        plain_wheel = _wheel_event(-120, Qt.KeyboardModifier.NoModifier, timestamp=1200)
        assert manager.eventFilter(parent, plain_wheel) is False
        assert manager.get_volume() == 1.0

        # Releasing Alt hides the overlay
        release = QKeyEvent(
            QEvent.Type.KeyRelease,
            Qt.Key.Key_Alt,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
        )
        assert manager.eventFilter(parent, release) is False
        assert not manager._overlay.isVisible()
    finally:
        manager.cleanup()
        parent.close()
        Settings().reset("player/global_volume")


def test_global_volume_toggle_mute_restores_previous_level():
    Settings().reset("player/global_volume")
    parent = QWidget()

    ctx = Context()
    manager = GlobalVolumeManager(context=ctx, parent=parent)

    try:
        manager.set_volume(0.4)
        manager.toggle_mute()
        assert manager.get_volume() == 0.0

        manager.toggle_mute()
        assert manager.get_volume() == 0.4
    finally:
        manager.cleanup()
        parent.close()
        Settings().reset("player/global_volume")

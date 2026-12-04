from gridplayer.params import env
from gridplayer.player.managers.base import ManagerBase
from gridplayer.settings import Settings
from gridplayer.utils.global_hotkeys import Win32GlobalHotkeys


class GlobalHotkeysManager(ManagerBase):
    """System-wide global keyboard shortcuts on Windows."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self._enabled = False
        self._suspended = False
        self._backend: Win32GlobalHotkeys | None = None

    @property
    def commands(self):
        return {
            "suspend_global_hotkeys": self.suspend,
            "resume_global_hotkeys": self.resume,
        }

    def init(self):
        self.set_enabled(bool(Settings().get("player/global_shortcuts")))

    def set_enabled(self, is_enabled: bool) -> None:
        self._enabled = bool(is_enabled) and env.IS_WINDOWS
        if not self._enabled:
            self._teardown_backend()
            return

        if self._backend is None:
            self._backend = Win32GlobalHotkeys(self)
            self._backend.triggered.connect(self._on_triggered)

        if not self._suspended:
            self.refresh()

    def refresh(self, *_) -> None:
        if not self._enabled or self._suspended or self._backend is None:
            return
        actions_manager = getattr(self._ctx, "actions_manager", None)
        if actions_manager is None:
            return
        self._backend.set_bindings(actions_manager.bindings)

    def suspend(self) -> None:
        """Temporarily release global hotkeys while recording shortcuts in Settings."""
        self._suspended = True
        if self._backend is not None:
            self._backend.clear()

    def resume(self) -> None:
        self._suspended = False
        if self._enabled:
            self.refresh()

    def cleanup(self) -> None:
        self._enabled = False
        self._teardown_backend()

    def _teardown_backend(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend.deleteLater()
            self._backend = None

    def _on_triggered(self, action_id: str) -> None:
        actions_manager = getattr(self._ctx, "actions_manager", None)
        if actions_manager is None:
            return
        self._log.debug("Global shortcut triggered: %s", action_id)
        actions_manager.trigger(action_id)

        if self._ctx.commands.is_window_away():
            self._ctx.commands.forget_minimize_pause()

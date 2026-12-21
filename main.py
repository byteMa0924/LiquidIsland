"""
LiquidIsland — Minimalist iOS 26 Liquid Glass Dynamic Island for Windows 11.
Entry point + Multi-Monitor Manager + System Tray Icon.
"""
import ctypes
from ctypes import wintypes
import json
import os
import sys
import time
import winreg
from typing import Dict, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter, QPixmap, QSurfaceFormat
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSlider,
    QSystemTrayIcon,
    QWidget,
    QWidgetAction,
)

from glass_widget import LiquidIslandWidget
from media_service import SMTCWorker, VolumeController


_AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_AUTOSTART_VALUE_NAME = "LiquidIsland"
_SINGLE_INSTANCE_MUTEX = "Local\\LiquidIsland_SingleInstance_Mutex_v1"
_SINGLE_INSTANCE_SERVER = "LiquidIsland_IPC_v1"
_ERROR_ALREADY_EXISTS = 183

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


def _acquire_single_instance_mutex() -> tuple[Optional[int], bool]:
    """Acquire a per-user named Win32 mutex. Returns (handle, already_exists)."""
    handle = _kernel32.CreateMutexW(None, False, _SINGLE_INSTANCE_MUTEX)
    err = ctypes.get_last_error()
    return (int(handle) if handle else None), (err == _ERROR_ALREADY_EXISTS)


def _notify_running_instance(timeout_sec: float = 1.5) -> bool:
    """Signal the already-running LiquidIsland instance to reveal itself."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        sock = QLocalSocket()
        sock.connectToServer(_SINGLE_INSTANCE_SERVER)
        if sock.waitForConnected(150):
            sock.write(b"ACTIVATE\n")
            sock.flush()
            sock.waitForBytesWritten(300)
            sock.disconnectFromServer()
            return True
        time.sleep(0.08)
    return False


def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'
    return f'"{os.path.abspath(sys.executable)}" "{os.path.abspath(__file__)}"'


def _is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _AUTOSTART_VALUE_NAME)
            return bool(str(val).strip())
    except OSError:
        return False


def _set_autostart_enabled(enabled: bool):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, _AUTOSTART_VALUE_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        pass


def _settings_path() -> str:
    base = os.path.join(os.path.expandvars(r"%LOCALAPPDATA%"), "LiquidIsland")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "settings.json")


def _load_settings() -> dict:
    try:
        with open(_settings_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_settings(data: dict):
    try:
        with open(_settings_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _resource_path(filename: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, filename)


def make_tray_icon() -> QIcon:
    ico_path = _resource_path("liquid_island.ico")
    if os.path.isfile(ico_path):
        icon = QIcon(ico_path)
        if not icon.isNull():
            return icon
    # Fallback vector liquid bubble icon
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QColor(220, 238, 255, 225))
    p.setBrush(QColor(28, 34, 46, 235))
    p.drawEllipse(6, 6, 52, 52)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 190))
    p.drawEllipse(16, 14, 14, 10)
    p.end()
    return QIcon(pix)


def main():
    # Single-instance guard: if already running, wake the existing instance and exit immediately.
    mutex_handle, already_exists = _acquire_single_instance_mutex()
    if already_exists:
        _notify_running_instance()
        if mutex_handle:
            _kernel32.CloseHandle(mutex_handle)
        sys.exit(0)

    # Must set OpenGL alpha buffer BEFORE creating QApplication for true transparent GL!
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setSamples(4)       # Hardware 4x MSAA anti-aliasing
    fmt.setSwapInterval(1)  # VSync silky 60fps+
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("LiquidIsland")

    # IPC server so subsequent launches reveal the existing instance instead of spawning duplicates.
    ipc_server = QLocalServer(app)
    QLocalServer.removeServer(_SINGLE_INSTANCE_SERVER)
    ipc_server.listen(_SINGLE_INSTANCE_SERVER)

    # Shared services across all screens (only 1 SMTC/lyrics/memory thread regardless of monitor count!)
    shared_smtc = SMTCWorker()
    shared_vol = VolumeController()
    settings = _load_settings()
    lyric_size_state = {"val": max(8, min(16, int(settings.get("lyric_font_size", 10))))}
    refraction_state = {"val": max(0, min(100, int(settings.get("refraction_pct", 50))))}
    ocean_mode_state = {"val": bool(settings.get("ocean_mode", False))}
    ocean_tint_state = {"val": max(0, min(100, int(settings.get("ocean_tint_pct", 0))))}
    ocean_freq_state = {"val": max(0, min(100, int(settings.get("ocean_freq_pct", 50))))}
    fps_state = {"val": 120 if int(settings.get("target_fps", 120)) >= 90 else 60}
    capture_mode_state = {"val": False}
    saved_ew = settings.get("exp_w")
    saved_eh = settings.get("exp_h")
    exp_size_state = {
        "val": (float(saved_ew), float(saved_eh)) if (saved_ew and saved_eh) else None
    }

    # Map screen.name() -> LiquidIslandWidget; supports 0, 1, or ALL monitors enabled simultaneously
    islands: Dict[str, LiquidIslandWidget] = {}
    enabled_screens: set[str] = set()

    def on_exp_size_changed(w_val: float, h_val: float):
        if w_val <= 1.0 or h_val <= 1.0:
            exp_size_state["val"] = None
            settings.pop("exp_w", None)
            settings.pop("exp_h", None)
            for isl in islands.values():
                isl.set_expanded_size(None, None)
        else:
            exp_size_state["val"] = (w_val, h_val)
            settings["exp_w"] = round(w_val, 1)
            settings["exp_h"] = round(h_val, 1)
            for isl in islands.values():
                isl.set_expanded_size(w_val, h_val)
        _save_settings(settings)

    def ensure_island(sc) -> LiquidIslandWidget:
        name = sc.name()
        w = islands.get(name)
        if w is None:
            w = LiquidIslandWidget(
                smtc=shared_smtc,
                vol_ctrl=shared_vol,
                target_screen=sc,
                lyric_font_size=lyric_size_state["val"],
                exp_size=exp_size_state["val"],
                on_exp_size_changed=on_exp_size_changed,
                target_fps=fps_state["val"],
                capture_mode=capture_mode_state["val"],
                refraction_pct=refraction_state["val"],
                ocean_mode=ocean_mode_state["val"],
                ocean_tint_pct=ocean_tint_state["val"],
                ocean_freq_pct=ocean_freq_state["val"],
            )
            islands[name] = w
        return w

    def set_screen_enabled(sc, checked: bool, persist: bool = True):
        name = sc.name()
        if checked:
            enabled_screens.add(name)
            w = ensure_island(sc)
            w.move_to_screen(sc)
        else:
            enabled_screens.discard(name)
            w = islands.get(name)
            if w is not None:
                w.hide()
        if persist:
            settings["enabled_screens"] = sorted(enabled_screens)
            _save_settings(settings)

    # Restore remembered multi-monitor selection (fallback to primary screen if none connected)
    saved_screens = settings.get("enabled_screens")
    restored_any = False
    if isinstance(saved_screens, list) and saved_screens:
        saved_set = {str(s) for s in saved_screens}
        for sc in QGuiApplication.screens():
            if sc.name() in saved_set:
                set_screen_enabled(sc, True, persist=False)
                restored_any = True
    if not restored_any:
        primary = QGuiApplication.primaryScreen()
        if primary:
            set_screen_enabled(primary, True, persist=False)

    # Clean up if a monitor is unplugged
    def on_screen_removed(sc):
        name = sc.name()
        w = islands.pop(name, None)
        if w is not None:
            w.close()

    app.screenRemoved.connect(on_screen_removed)

    # Clean System Tray Icon (matches the new Liquid Glass bubble app icon)
    app_icon = make_tray_icon()
    app.setWindowIcon(app_icon)
    tray = QSystemTrayIcon(app_icon, app)
    tray.setToolTip("LiquidIsland 液态玻璃灵动岛")

    menu = QMenu()
    act_toggle = QAction("隐藏 / 显示全部", menu)

    def toggle_vis():
        any_vis = any(w.isVisible() for w in islands.values())
        if any_vis:
            for w in islands.values():
                w.hide()
        else:
            targets = [sc for sc in QGuiApplication.screens() if sc.name() in enabled_screens]
            if not targets and QGuiApplication.primaryScreen():
                targets = [QGuiApplication.primaryScreen()]
            for sc in targets:
                set_screen_enabled(sc, True)

    act_toggle.triggered.connect(toggle_vis)

    act_snap = QAction("全部归位到顶部居中", menu)

    def snap_all():
        for sc in QGuiApplication.screens():
            if sc.name() in enabled_screens:
                w = ensure_island(sc)
                w.show()
                w.snap_to_top_center(sc)

    act_snap.triggered.connect(snap_all)

    # Multi-select screen checkboxes: can check 0, 1, or ALL monitors!
    screen_menu = QMenu("显示屏幕（可多选）", menu)

    def rebuild_screen_menu():
        screen_menu.clear()
        screens = QGuiApplication.screens()
        prim = QGuiApplication.primaryScreen()
        for idx, sc in enumerate(screens, start=1):
            geo = sc.geometry()
            dpr = sc.devicePixelRatio()
            pw = int(round(geo.width() * dpr))
            ph = int(round(geo.height() * dpr))
            tag = "主屏 · " if sc == prim else ""
            label = f"屏幕 {idx} ({tag}{pw}×{ph})"
            act = QAction(label, screen_menu)
            act.setCheckable(True)
            w = islands.get(sc.name())
            act.setChecked(sc.name() in enabled_screens and w is not None and w.isVisible())
            act.toggled.connect(lambda checked, target_sc=sc: set_screen_enabled(target_sc, checked))
            screen_menu.addAction(act)

        screen_menu.addSeparator()
        act_all = QAction("全部勾选", screen_menu)
        act_all.triggered.connect(lambda: [set_screen_enabled(sc, True) for sc in QGuiApplication.screens()])
        act_none = QAction("全部取消", screen_menu)
        act_none.triggered.connect(lambda: [set_screen_enabled(sc, False) for sc in QGuiApplication.screens()])
        screen_menu.addAction(act_all)
        screen_menu.addAction(act_none)

    screen_menu.aboutToShow.connect(rebuild_screen_menu)
    rebuild_screen_menu()

    # Live lyric font size slider right inside the tray menu (persisted to %LOCALAPPDATA%\LiquidIsland\settings.json)
    lyric_size_action = QWidgetAction(menu)
    slider_box = QWidget(menu)
    row = QHBoxLayout(slider_box)
    row.setContentsMargins(14, 6, 14, 6)
    row.setSpacing(8)
    lbl_title = QLabel("界面字号", slider_box)
    slider = QSlider(Qt.Orientation.Horizontal, slider_box)
    slider.setRange(8, 16)
    slider.setSingleStep(1)
    slider.setPageStep(1)
    slider.setFixedWidth(106)
    slider.setValue(lyric_size_state["val"])
    lbl_val = QLabel(f"{lyric_size_state['val']}pt", slider_box)
    lbl_val.setFixedWidth(30)
    lbl_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def on_lyric_size_changed(val: int):
        lyric_size_state["val"] = val
        lbl_val.setText(f"{val}pt")
        for w in islands.values():
            w.set_lyric_font_size(val)
        settings["lyric_font_size"] = val
        _save_settings(settings)

    slider.valueChanged.connect(on_lyric_size_changed)
    row.addWidget(lbl_title)
    row.addWidget(slider)
    row.addWidget(lbl_val)
    lyric_size_action.setDefaultWidget(slider_box)

    # Live glass refraction intensity & inward reach slider (0% flat clear glass .. 50% default .. 100% full-body lens)
    refract_action = QWidgetAction(menu)
    refract_box = QWidget(menu)
    rrow = QHBoxLayout(refract_box)
    rrow.setContentsMargins(14, 6, 14, 6)
    rrow.setSpacing(8)
    lbl_ref_title = QLabel("玻璃折射", refract_box)
    ref_slider = QSlider(Qt.Orientation.Horizontal, refract_box)
    ref_slider.setRange(0, 100)
    ref_slider.setSingleStep(5)
    ref_slider.setPageStep(10)
    ref_slider.setFixedWidth(106)
    ref_slider.setValue(refraction_state["val"])
    lbl_ref_val = QLabel(f"{refraction_state['val']}%", refract_box)
    lbl_ref_val.setFixedWidth(34)
    lbl_ref_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def on_refract_changed(val: int):
        refraction_state["val"] = val
        lbl_ref_val.setText(f"{val}%")
        for w in islands.values():
            w.set_refraction_pct(val)
        settings["refraction_pct"] = val
        _save_settings(settings)

    ref_slider.valueChanged.connect(on_refract_changed)
    rrow.addWidget(lbl_ref_title)
    rrow.addWidget(ref_slider)
    rrow.addWidget(lbl_ref_val)
    refract_action.setDefaultWidget(refract_box)

    # Live ocean color tint slider (0% pure crystal clear water .. 100% deep tropical sapphire sea)
    ocean_tint_action = QWidgetAction(menu)
    tint_box = QWidget(menu)
    trow = QHBoxLayout(tint_box)
    trow.setContentsMargins(14, 6, 14, 6)
    trow.setSpacing(8)
    lbl_tint_title = QLabel("海面染色", tint_box)
    tint_slider = QSlider(Qt.Orientation.Horizontal, tint_box)
    tint_slider.setRange(0, 100)
    tint_slider.setSingleStep(5)
    tint_slider.setPageStep(10)
    tint_slider.setFixedWidth(106)
    tint_slider.setValue(ocean_tint_state["val"])
    lbl_tint_val = QLabel(f"{ocean_tint_state['val']}%", tint_box)
    lbl_tint_val.setFixedWidth(34)
    lbl_tint_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def on_ocean_tint_changed(val: int):
        ocean_tint_state["val"] = val
        lbl_tint_val.setText(f"{val}%")
        for w in islands.values():
            w.set_ocean_tint_pct(val)
        settings["ocean_tint_pct"] = val
        _save_settings(settings)

    tint_slider.valueChanged.connect(on_ocean_tint_changed)
    trow.addWidget(lbl_tint_title)
    trow.addWidget(tint_slider)
    trow.addWidget(lbl_tint_val)
    ocean_tint_action.setDefaultWidget(tint_box)

    # Live ocean auto-ripple frequency slider (0% calm mirror .. 50% default .. 100% lively ripples)
    ocean_freq_action = QWidgetAction(menu)
    freq_box = QWidget(menu)
    frow = QHBoxLayout(freq_box)
    frow.setContentsMargins(14, 6, 14, 6)
    frow.setSpacing(8)
    lbl_freq_title = QLabel("水波频率", freq_box)
    freq_slider = QSlider(Qt.Orientation.Horizontal, freq_box)
    freq_slider.setRange(0, 100)
    freq_slider.setSingleStep(5)
    freq_slider.setPageStep(10)
    freq_slider.setFixedWidth(106)
    freq_slider.setValue(ocean_freq_state["val"])
    lbl_freq_val = QLabel(f"{ocean_freq_state['val']}%", freq_box)
    lbl_freq_val.setFixedWidth(34)
    lbl_freq_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def on_ocean_freq_changed(val: int):
        ocean_freq_state["val"] = val
        lbl_freq_val.setText(f"{val}%")
        for w in islands.values():
            w.set_ocean_freq_pct(val)
        settings["ocean_freq_pct"] = val
        _save_settings(settings)

    freq_slider.valueChanged.connect(on_ocean_freq_changed)
    frow.addWidget(lbl_freq_title)
    frow.addWidget(freq_slider)
    frow.addWidget(lbl_freq_val)
    ocean_freq_action.setDefaultWidget(freq_box)

    def activate_existing_instance():
        targets = [sc for sc in QGuiApplication.screens() if sc.name() in enabled_screens]
        if not targets:
            prim = QGuiApplication.primaryScreen()
            if prim is not None:
                targets = [prim]
                enabled_screens.add(prim.name())
        for sc in targets:
            w = ensure_island(sc)
            w.reveal_attention()

    def on_ipc_connection():
        activated = False
        while ipc_server.hasPendingConnections():
            conn = ipc_server.nextPendingConnection()
            if conn is None:
                continue
            conn.waitForReadyRead(100)
            _ = conn.readAll()
            conn.disconnectFromServer()
            conn.deleteLater()
            activated = True
        if activated:
            activate_existing_instance()

    ipc_server.newConnection.connect(on_ipc_connection)

    def quit_all():
        ipc_server.close()
        for w in list(islands.values()):
            w.close()
        shared_smtc.stop()
        tray.hide()
        app.quit()

    act_quit = QAction("退出 LiquidIsland", menu)
    act_quit.triggered.connect(quit_all)

    act_reset_size = QAction("恢复默认卡片大小", menu)
    act_reset_size.triggered.connect(lambda: on_exp_size_changed(0.0, 0.0))

    # Surface material style submenu (Liquid Glass vs Top-Down Real-Time Ocean Surface)
    style_menu = QMenu("材质风格", menu)
    act_style_glass = QAction("液态玻璃（Liquid Glass）", style_menu)
    act_style_glass.setCheckable(True)
    act_style_ocean = QAction("俯视海面（实时波浪）", style_menu)
    act_style_ocean.setCheckable(True)

    def apply_ocean_mode(enabled: bool):
        ocean_mode_state["val"] = enabled
        act_style_glass.setChecked(not enabled)
        act_style_ocean.setChecked(enabled)
        for isl in islands.values():
            isl.set_ocean_mode(enabled)
        settings["ocean_mode"] = enabled
        _save_settings(settings)

    act_style_glass.setChecked(not ocean_mode_state["val"])
    act_style_ocean.setChecked(ocean_mode_state["val"])
    act_style_glass.triggered.connect(lambda: apply_ocean_mode(False))
    act_style_ocean.triggered.connect(lambda: apply_ocean_mode(True))
    style_menu.addAction(act_style_glass)
    style_menu.addAction(act_style_ocean)

    # Active animation FPS submenu (60 FPS vs 120 FPS; static idle auto-throttles to 30 FPS)
    fps_menu = QMenu("动画帧率（静止 30 FPS）", menu)
    act_fps_60 = QAction("60 FPS（均衡省电）", fps_menu)
    act_fps_60.setCheckable(True)
    act_fps_120 = QAction("120 FPS（高刷丝滑）", fps_menu)
    act_fps_120.setCheckable(True)

    def apply_fps(val: int):
        fps_state["val"] = val
        act_fps_60.setChecked(val == 60)
        act_fps_120.setChecked(val == 120)
        for isl in islands.values():
            isl.set_target_fps(val)
        settings["target_fps"] = val
        _save_settings(settings)

    act_fps_60.setChecked(fps_state["val"] == 60)
    act_fps_120.setChecked(fps_state["val"] == 120)
    act_fps_60.triggered.connect(lambda: apply_fps(60))
    act_fps_120.triggered.connect(lambda: apply_fps(120))
    fps_menu.addAction(act_fps_60)
    fps_menu.addAction(act_fps_120)

    act_capture_mode = QAction("截图 / 录屏模式（冻结背景）", menu)
    act_capture_mode.setCheckable(True)
    act_capture_mode.setChecked(False)

    def toggle_capture_mode(checked: bool):
        capture_mode_state["val"] = checked
        for isl in islands.values():
            isl.set_capture_mode(checked)

    act_capture_mode.toggled.connect(toggle_capture_mode)

    act_autostart = QAction("开机自动启动", menu)
    act_autostart.setCheckable(True)
    act_autostart.setChecked(_is_autostart_enabled())
    act_autostart.toggled.connect(_set_autostart_enabled)

    menu.addAction(act_toggle)
    menu.addAction(act_snap)
    menu.addAction(act_reset_size)
    menu.addAction(act_capture_mode)
    menu.addMenu(style_menu)
    menu.addMenu(screen_menu)
    menu.addMenu(fps_menu)
    menu.addSeparator()
    menu.addAction(lyric_size_action)
    menu.addAction(refract_action)
    menu.addAction(ocean_tint_action)
    menu.addAction(ocean_freq_action)
    menu.addSeparator()
    menu.addAction(act_autostart)
    menu.addSeparator()
    menu.addAction(act_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: toggle_vis() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
    )
    tray.show()

    exit_code = app.exec()
    ipc_server.close()
    if mutex_handle:
        _kernel32.CloseHandle(mutex_handle)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()

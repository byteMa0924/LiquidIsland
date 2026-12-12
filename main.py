"""
LiquidIsland — Minimalist iOS 26 Liquid Glass Dynamic Island for Windows 11.
Entry point + Multi-Monitor Manager + System Tray Icon.
"""
import json
import os
import sys
import winreg
from typing import Dict

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter, QPixmap, QSurfaceFormat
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


def make_tray_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QColor(210, 235, 255, 220))
    p.setBrush(QColor(25, 38, 64, 215))
    p.drawRoundedRect(6, 18, 52, 28, 14, 14)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(110, 220, 255, 240))
    p.drawEllipse(18, 26, 12, 12)
    p.setBrush(QColor(255, 255, 255, 220))
    p.drawRoundedRect(35, 29, 14, 6, 3, 3)
    p.end()
    return QIcon(pix)


def main():
    # Must set OpenGL alpha buffer BEFORE creating QApplication for true transparent GL!
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setSwapInterval(1)  # VSync silky 60fps+
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("LiquidIsland")

    # Shared services across all screens (only 1 SMTC/lyrics/memory thread regardless of monitor count!)
    shared_smtc = SMTCWorker()
    shared_vol = VolumeController()
    settings = _load_settings()
    lyric_size_state = {"val": max(8, min(16, int(settings.get("lyric_font_size", 10))))}
    fps_state = {"val": 120 if int(settings.get("target_fps", 120)) >= 90 else 60}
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
            )
            islands[name] = w
        return w

    def set_screen_enabled(sc, checked: bool):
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

    # Enable primary screen by default on launch
    primary = QGuiApplication.primaryScreen()
    if primary:
        set_screen_enabled(primary, True)

    # Clean up if a monitor is unplugged
    def on_screen_removed(sc):
        name = sc.name()
        w = islands.pop(name, None)
        if w is not None:
            w.close()

    app.screenRemoved.connect(on_screen_removed)

    # Clean System Tray Icon
    tray = QSystemTrayIcon(make_tray_icon(), app)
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

    def quit_all():
        for w in list(islands.values()):
            w.close()
        shared_smtc.stop()
        tray.hide()
        app.quit()

    act_quit = QAction("退出 LiquidIsland", menu)
    act_quit.triggered.connect(quit_all)

    act_reset_size = QAction("恢复默认卡片大小", menu)
    act_reset_size.triggered.connect(lambda: on_exp_size_changed(0.0, 0.0))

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

    act_autostart = QAction("开机自动启动", menu)
    act_autostart.setCheckable(True)
    act_autostart.setChecked(_is_autostart_enabled())
    act_autostart.toggled.connect(_set_autostart_enabled)

    menu.addAction(act_toggle)
    menu.addAction(act_snap)
    menu.addAction(act_reset_size)
    menu.addMenu(screen_menu)
    menu.addMenu(fps_menu)
    menu.addSeparator()
    menu.addAction(lyric_size_action)
    menu.addSeparator()
    menu.addAction(act_autostart)
    menu.addSeparator()
    menu.addAction(act_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: toggle_vis() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
    )
    tray.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()

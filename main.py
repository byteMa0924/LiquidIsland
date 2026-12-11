"""
LiquidIsland — Minimalist iOS 26 Liquid Glass Dynamic Island for Windows 11.
Entry point + System Tray Icon.
"""
import sys
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap, QSurfaceFormat
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from glass_widget import LiquidIslandWidget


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

    island = LiquidIslandWidget()
    island.show()

    # Clean System Tray Icon
    tray = QSystemTrayIcon(make_tray_icon(), app)
    tray.setToolTip("LiquidIsland 液态玻璃灵动岛")

    menu = QMenu()
    act_toggle = QAction("隐藏 / 显示灵动岛", menu)

    def toggle_vis():
        if island.isVisible():
            island.hide()
        else:
            island.show()

    act_toggle.triggered.connect(toggle_vis)
    act_snap = QAction("归位到顶部居中", menu)
    act_snap.triggered.connect(lambda: (island.show(), island.snap_to_top_center()))
    act_quit = QAction("退出 LiquidIsland", menu)
    act_quit.triggered.connect(lambda: (island.close(), tray.hide(), app.quit()))

    menu.addAction(act_toggle)
    menu.addAction(act_snap)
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

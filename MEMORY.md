# LiquidIsland 项目记忆（MEMORY.md）

## 1. 项目定位
**LiquidIsland** 是一款面向 Windows 10/11 的 **iOS 26 Liquid Glass（液态玻璃）风格灵动岛**桌面悬浮工具，基于 **PyQt6 + OpenGL GLSL 实时水滴光学折射着色器**打造。

## 2. 核心模块结构
- `main.py`：程序入口、单实例守护（Win32 Named Mutex `Local\LiquidIsland_SingleInstance_Mutex_v1` + `QLocalServer` IPC `LiquidIsland_IPC_v1`）、多显示器管理（共享一套后台服务，多屏勾选状态持久化）、系统托盘菜单（隐藏/显示、归位、恢复大小、截图/录屏模式、显示屏幕多选、60/120 FPS 切换、界面字号 `8pt~16pt`、开机自启）、设置持久化（`%LOCALAPPDATA%\LiquidIsland\settings.json`）。
- `glass_widget.py`：灵动岛主渲染与交互核心（GLSL 双 SDF 水滴折射 + 5 采样光谱色散、弹簧物理动画、四态切换：待机时钟 / 播放收起胶囊 / 展开卡片（横版紧凑 & 竖版大封面海报 + 沉浸式滚动歌词）/ 音量条、自由拖动与顶部 Metaball 水滴融合吸附涟漪、四角无极缩放 + 过拉液态橡皮筋压缩收回）。
- `backdrop.py`：Win32 GDI `BitBlt` 零回环局部桌面抓取、`WDA_EXCLUDEFROMCAPTURE` 动态开关（供截图/录屏模式冻结全画布背景使用）、全屏应用检测、局部亮度采样（自动切换黑白高对比文字）。
- `media_service.py`：Windows 原生 SMTC 媒体控制、多源同步 LRC 歌词（网易云直连 + LRCLIB 兜底，含完整 `lyric_lines` 列表供沉浸式滚动歌词使用）、CoreAudio 音量控制（支持耳机/扬声器热插拔重绑）。
- `netease_reader.py`：网易云音乐只读内存探针（无注入 `ReadProcessMemory` 读取 `cloudmusic.dll`），提供毫秒级真实进度、总时长与 `song_id`。

## 3. 用户审美与交互约定（重要）
- **极简无痕美学**：绝不堆砌多余按钮。辅助按钮（如右上角 42° Apple SF Symbols 风格图钉）**无论是否激活，平时完全隐形**，仅在鼠标移近右上角时通过弹簧柔和淡入，移走即淡化消失。
- **动态音波克制**：只在收起成胶囊时显示动态音波条；展开态（大海报卡片）不显示音波。
- **图钉固定 & 橡皮筋收回**：
  - 点击右上角图钉可固定展开（点外部不自动收回），钉住期间仍可四角无极缩放；
  - 拖动角落超过最小卡片高度（`156px`）后进入**液态橡皮筋压缩区**（`48px ~ 156px`），卡片柔和压扁变圆并微淡内容，中途松手稳稳弹回最小卡片绝不误收；继续拖过 `48px` 则承接动量丝滑融回胶囊，自动关闭钉住，且保留原本记忆的展开卡片尺寸。
- **大海报卡片点击分工（方案 1）**：
  - 点击大封面（或切换后点击歌词舞台区）：平滑切换「大封面 ↔ Apple Music 风格居中渐隐沉浸式滚动歌词」；
  - 点击下方歌名/歌手行：通过 `orpheus://` 跳转到网易云音乐歌曲页（横版紧凑卡片保持点封面或歌名均可跳转）。
- **沟通习惯**：遇到交互冲突或布局审美选择时，先给 2~3 个克制方案讨论确认，再动手改代码。

## 4. 开发、测试与打包工作流
- **日常调试**：直接运行项目根目录 `启动灵动岛.bat`（使用 `.venv\Scripts\pythonw.exe main.py`，无控制台黑框，改代码后退出托盘重开即可秒测）。
- **打包发布**：`dist/` 和 `build/` 在 `.gitignore` 中被忽略，不进 Git；所有功能打磨完毕后，统一用 PyInstaller 按 `LiquidIsland.spec` 打包覆盖本地 `dist\LiquidIsland.exe`，发布新版时再上传到 GitHub Releases 留档。

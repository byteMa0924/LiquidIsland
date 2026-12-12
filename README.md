# LiquidIsland

Windows 11 液态玻璃灵动岛（iOS 26 Liquid Glass 风格），基于 **PyQt6 + OpenGL GLSL 实时水滴光学折射着色器**打造。

## 核心特性

- **水滴级清透光学折射**：
  - 采用双 SDF 光学折射场（`fieldR = minHalf` 平滑过渡）+ 水滴弯月面曲面折射公式 + 全表面光学微放大 + 5 采样连续光谱色散，呈现清透通亮的液态玻璃质感。
  - `WDA_EXCLUDEFROMCAPTURE` 零回环实时抓取背后桌面，局部采样胶囊下方亮度自动切换黑白高对比度文字。
- **两滴液态玻璃 Metaball 相融吸附 + 落位涟漪**：
  - 按住空白处可拖到屏幕任意位置（拖动时保持展开）；仅在拖动靠近屏幕顶部正中央时，顶端悄然渗出一颗倒挂透明水滴。
  - 靠近磁吸区时，两颗水滴之间实时拉出折射光亮的 Metaball 液态融合桥，松手后弹簧顺滑吸回顶边，并伴随柔和的顶部珠光微亮与光学水波涟漪。
- **防误触交互 & 四角无极缩放（iOS 26 大封面海报卡片）**：
  - 媒体胶囊采用**单击展开**、移开鼠标保持展开、**点击卡片外任意位置**自动收纳；待机时钟胶囊保持悬停自动显示日期/星期。
  - 展开卡片拖动任意一角可无极自由缩放（自动持久化记忆尺寸，双击角落或托盘菜单一键还原）；拉高后平滑演变为 iOS 26 竖版大封面海报卡片，附带动态音频条、剩余时间倒计时与底部内置系统音量滑条。
- **全能媒体控制 & 网易云毫秒级实时进度 / 歌词 / 专辑**：
  - 原生对接 Windows SMTC（支持网易云音乐、QQ 音乐、Spotify、Edge/Chrome、Apple Music 等）。
  - 内置网易云只读内存探针（无注入），精准读取毫秒级真实进度、总时长与曲目 ID；自动拉取 `512×512` 高清封面、专辑名（显示为 `歌手 · 专辑名`）与卡点同步 LRC 歌词（网易云直连 + LRCLIB 兜底）；展开态点击封面或歌名通过 `orpheus://` 协议直达网易云客户端歌曲页。
- **多屏自由多选、高刷帧率切换 & 局部截屏优化**：
  - 系统托盘右键支持「**显示屏幕（可多选）**」（可同时在笔记本与外接显示器显示、仅显示单屏、或全部隐藏，共用单套后台线程）。
  - 托盘支持「**动画帧率（静止 30 FPS）**」实时切换 **60 FPS / 120 FPS**（`PreciseTimer` 驱动高刷，完全静止待机自动降到 30 FPS）；配合 `GL_UNPACK_ROW_LENGTH` 局部截屏与局部纹理上传，120 FPS 运行下整机 CPU 占用仅约 ~0.5%。
  - 托盘内联「**界面字号**（`8pt ~ 16pt`）」无极滑块实时等比缩放全界面文字与胶囊/卡片尺寸，并内置「**开机自动启动**」开关，设置自动持久化保存。

## 快速开始（Windows 10/11）

### 方式一：直接下载单文件版（推荐，无需安装 Python）
前往右侧 **[Releases](https://github.com/byteMa0924/LiquidIsland/releases/latest)** 下载 **`LiquidIsland.exe`**，双击即可运行（无控制台黑框，支持右键托盘开启「开机自动启动」）。

### 方式二：从源码运行（Python 3.10+）

```powershell
git clone https://github.com/byteMa0924/LiquidIsland.git
cd LiquidIsland

# 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 启动
.\.venv\Scripts\pythonw.exe main.py
```

> **网易云音乐提示**：请在网易云音乐「设置 → 系统」中勾选 **开启 SMTC**，即可获得完整封面、专辑名、实时进度条与卡点歌词体验。

## 交互说明

| 操作 | 效果 |
| --- | --- |
| 待机态鼠标悬停 | 自动滑开显示 `X月X日 周X  HH:MM` |
| 播放态单击胶囊 | 展开媒体卡片（移开鼠标保持展开，点卡片外任意位置自动收纳） |
| 拖动展开卡片四角 | 无极缩放尺寸；拉高自动变身 iOS 26 大封面海报卡片（双击角落恢复默认） |
| 按住空白处拖动 | 拖至任意位置（跨屏可用，拖动时保持展开） |
| 拖近顶部正中央并松手 | 倒挂水滴浮现 → 两滴 Metaball 相融 → 弹簧吸回并泛起光学涟漪 |
| 展开态点击封面或歌名 | 直接跳转网易云客户端该歌曲页面 |
| 胶囊上滚动鼠标滚轮 | 呼出弹簧平滑音量条（支持点击静音、拖拽调节、耳机热插拔） |
| 右键系统托盘图标 | 多选显示屏幕、切换 60/120 FPS 帧率、调节全局界面字号、开机自动启动、归位顶部、恢复默认卡片大小 |

## 致谢

- 水滴清透双 SDF 折射场与连续光谱色散光学思路参考了开源项目 [bilalgursen/liquid-glass](https://github.com/bilalgursen/liquid-glass)（Glisse Optics）。
- 网易云音乐只读时间轴探测思路参考了开源项目 [af-desktop/AF-Media-Bar](https://github.com/af-desktop/AF-Media-Bar) 与 [Kxnrl/NetEase-Cloud-Music-DiscordRPC](https://github.com/Kxnrl/NetEase-Cloud-Music-DiscordRPC)。

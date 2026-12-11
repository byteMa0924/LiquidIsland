# LiquidIsland

Windows 11 液态玻璃灵动岛（iOS 26 Liquid Glass 风格），基于 **PyQt6 + OpenGL GLSL 实时光学折射着色器**打造。

## 主要特性

- **真实液态玻璃光学折射**：`WDA_EXCLUDEFROMCAPTURE` 零回环实时抓取背后桌面，GPU 渲染正向边缘凸透镜折射、RGB 色散、菲涅尔高光与鼠标跟随反光。
- **平滑外展刘海 + 自由拖动**：顶部居中吸附时呈现舒展的椭圆外翻 S 曲线刘海；按住空白处可拖到屏幕任意位置（拖动时保持展开），拖回顶部自动磁吸贴合，双击或托盘菜单一键归位。
- **全能媒体控制 & 毫秒级实时进度/歌词**：
  - 原生对接 Windows SMTC（支持网易云音乐、QQ 音乐、Spotify、Edge/Chrome、Apple Music 等）。
  - 内置网易云音乐只读内存探针（无注入），精准读取毫秒级真实播放进度、总时长与曲目 ID，解决网易云 SMTC 不上报时间轴的问题。
  - 自动拉取同步 LRC 歌词（网易云直连 + LRCLIB 兜底），收起态支持渐隐跑马灯，展开卡片展示双行歌词、切歌/暂停、实时进度条（支持 SMTC Seek 的播放器可直接拖拽进度），点击封面或歌名直达网易云歌曲页。
- **丝滑音量胶囊 & 系统自适应**：鼠标滚轮呼出弹簧平滑音量条（支持点击静音、拖拽调节、耳机/音响热插拔）；局部采样胶囊下方背景亮度自动切换黑白文字；全屏游戏/视频自动隐藏。

## 快速开始（Windows 10/11，Python 3.10+）

```powershell
git clone https://github.com/byteMa0924/LiquidIsland.git
cd LiquidIsland

# 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 启动（或直接双击 启动灵动岛.bat）
.\.venv\Scripts\pythonw.exe main.py
```

> **网易云音乐用户提示**：请在网易云音乐「设置 → 系统」中勾选 **开启 SMTC**，即可获得完整封面、实时进度条与卡点歌词体验。

## 交互说明

| 操作 | 效果 |
| --- | --- |
| 鼠标悬停胶囊 | 展开媒体卡片 / 显示日期与星期 |
| 按住空白处拖动 | 拖至任意位置（跨屏可用，拖动时保持展开） |
| 拖回屏幕顶部居中 / 双击空白处 | 磁吸归位到顶部居中 |
| 展开态点击封面或歌名 | 跳转到网易云该歌曲页面 |
| 胶囊上滚动鼠标滚轮 | 呼出音量条并平滑调节系统音量 |
| 左键点击系统托盘图标 | 快速显示 / 隐藏灵动岛 |

## 致谢

- 网易云音乐只读时间轴探测思路参考了开源项目 [af-desktop/AF-Media-Bar](https://github.com/af-desktop/AF-Media-Bar) 与 [Kxnrl/NetEase-Cloud-Music-DiscordRPC](https://github.com/Kxnrl/NetEase-Cloud-Music-DiscordRPC)。

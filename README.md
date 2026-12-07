# iPhoneLogcatTools

跨平台（macOS / Windows / Linux）日志查看器，同时支持 **Android logcat** 与 **iPhone / iPad syslog**。

![界面预览](picture/image.png)

## 功能

- 平台一键切换：Android / iOS；设备列表在后台探测并每 15 秒自动刷新，不阻塞界面
- 工具路径按平台分别记忆（`adb` / `idevicesyslog`），重启后自动恢复
- 布局参照 Android Studio Logcat：等宽字体、紧凑行高、无网格线、日志整行按级别着色（Android Studio 浅色主题配色，时间/进程保留灰阶）
- 固定浅色主题：系统切到深色模式时界面仍是白底深色字（Fusion 样式 + 浅色调色板，打包版还写了 `NSRequiresAquaSystemAppearance`），日志级别配色不会因为系统主题变成白底白字
- 应用选择器：Android 通过 `pm list packages` 在后台列出已安装应用，可搜索、可多选；iOS 用日志中出现的进程名自动填充。选中应用后只保留该应用的日志，容量上限完全按当前应用计算（其他应用不占名额）
- 应用崩溃不丢日志：PID 映射只增不减，并从 `AndroidRuntime` 崩溃块的 `Process: ... PID: ...` 补全归属；应用重启换了 PID 也会自动重新解析后接上
- 级别过滤收在一个「级别」菜单里，勾选需要的 V / D / I / W / E / F，菜单顶部带「全选 / 反选 / 取消全选」，按钮上实时显示当前启用范围
- 多条件实时过滤：空格分隔为「与」、`|`/`OR` 为「或」、`/正则/` 正则、`-` 取反，支持 `tag:` `msg:` `app:` `pid:` `level:` `time:` 字段（详见下文「搜索语法」）
- 搜索历史：自动记录最近 15 条查询（去重），点搜索框最前面的向下三角即可查看与套用，也支持输入时下拉补全、按 ↓ 弹出；重启后自动读回上次查询与历史
- 常用查询：把当前条件命名保存（最多 20 条），从同一个下拉菜单一键套用，同名片覆盖、可单独删除
- 日志容量可配置，默认 200000 条，超出后丢弃最旧数据
- 合并多行：堆栈等续行并入首行，查询条件同样命中续行内容
- 复制：右键按列复制（时间 / 级别 / 进程 / 标签 / 内容）、复制当前行完整内容；多选后可复制所选日志（`Ctrl+C` 同样有效），`Ctrl+F` 聚焦过滤框
- 日志保存：导出为 `.log`（默认文件名 `logcat_日期_时间.log`），默认保存全部，也可仅保存当前筛选结果
- 自动换行（仅内容列）、自动滚动（点选或多选日志时自动暂停跟随，点「自动滚动」恢复）、跳到首行、实时采集速率
- 时间显示固定 4 位毫秒；「视图 → 时间格式」可切换 月-日/仅时刻、是否带毫秒，也可自定义格式标记（`YYYY MM DD HH mm ss SSSS`）
- 「视图」里还能调字体大小、显示哪些列（级别 / 进程 / 标签 / 内容）、进程列显示为「包名（进程ID）」还是「包名」
- 状态栏右下角实时估算当前日志保存为 `.log` 的大小（如 `约 12MB345KB`，不足 1MB 只显示 KB）
- 采集线程与 UI 解耦：暂停时持续排空管道但丢弃数据，停止时立即终止子进程，不阻塞界面
- 所有界面配置（容量、时间格式、字体大小、列宽/列显隐、进程显示、自动换行、自动滚动、级别、工具路径、搜索历史等）持久化在 `QSettings`；配置被清空或首次运行时自动使用默认值

## 环境准备

打包版自带 Python 与 Qt，**不需要安装 Java**；源码运行只需要 Python 3.10+ 与 PySide6。

程序打开时会检测当前平台的外部依赖（Android：adb；iOS：idevicesyslog / idevice_id / ideviceinfo）。检测到缺失时会弹出提示，可以选择：

- **自动下载并配置**：目前 adb 支持全自动下载、校验并填入工具栏；
- **手动指定路径**：打开系统文件对话框选择已有工具；
- **稍后再说**：本次不处理；勾选「以后不再提示」后会关闭自动检测。

iOS 的 `libimobiledevice` 在 macOS / Linux 依赖系统包管理器、Windows 只有社区构建，因此不会静默下载第三方二进制，提示里会给出对应平台的安装命令，并支持手动指定路径。

### Python 依赖

```bash
bash scripts/setup.sh          # macOS / Linux
scripts\setup.bat              # Windows
```

脚本会创建 `.venv`、复用系统已有 PySide6，并检测设备工具链。

### Android

需要 `adb`。自动探测顺序：`ADB_PATH` → `PATH` → `ANDROID_HOME` / `ANDROID_SDK_ROOT` → 常见 SDK 目录 → 本工具自动下载的副本。

首次进入 Android 且上面都找不到时，工具会在后台从 Google 官方源下载对应平台的 Platform-Tools，解压到用户数据目录（macOS：`~/Library/Application Support/iPhoneLogcatTools/adb`；Windows：`%APPDATA%\iPhoneLogcatTools\adb`；Linux：`$XDG_DATA_HOME/iPhoneLogcatTools/adb`），校验 `adb version` 通过后自动填入工具栏。下载依赖系统自带的 `curl`；失败时会提示手动选择路径，下次启动自动重试。设置 `ILOGCAT_SKIP_ADB_DOWNLOAD=1` 可禁用自动下载（CI 冒烟测试使用）。

### iOS（iOS 采集依赖 libimobiledevice）

| 系统 | 安装方式 |
| --- | --- |
| macOS | `brew install libimobiledevice` |
| Linux | `sudo apt install libimobiledevice-utils` |
| Windows | 安装 libimobiledevice Windows 版并将 `idevicesyslog.exe` 加入 `PATH` |

也可在界面中手动指定 `idevicesyslog` 路径。首次连接需在 iPhone 上点击「信任此电脑」。

## 启动（从源码运行）

```bash
bash scripts/run.sh            # macOS / Linux
scripts\run.bat                # Windows
```

或：

```bash
python3 -m app
python3 -m app --version       # 查看版本
```

## 使用说明

1. 在左上角的 `Android` / `iOS` 分段按钮切换平台，设备列表会自动刷新，也可点「刷新」立即探测。
2. 选择设备后点击「开始采集」；「暂停」暂停写入列表，「停止」结束采集。
3. 点「应用：全部」打开应用选择器：搜索后点击应用名（整行可点）勾选一个或多个应用，不勾选即显示全部；Android 的 `com.demo:push` 子进程会随主应用一起显示。选中应用后其他应用的日志会从列表里移除，20 万条上限只统计当前应用；清除筛选有两种方式：按钮右侧出现的小「✕」，或弹窗底部的「显示全部」。
4. 点「级别：全部」勾选要显示的级别，按钮会显示为「级别：全部 / 5/7 / E」等当前状态。
5. 搜索框输入即生效（350ms 防抖），支持多条件、或、正则、排除与字段限定，语法见下节；`Ctrl+F` 可快速聚焦。语法有误时搜索框会标红并在状态栏提示原因（该条件被忽略，其余条件照常生效）。点搜索框最前面的小三角可查看并套用最近 15 条查询。
6. 表格右键可复制选中日志（`Ctrl+C`），或跳转到首行 / 最新；「保存」导出 `.log` 文件，默认保存全部，也可只保存当前筛选结果。
7. 「视图」菜单集中了自动换行、合并多行、自动滚动、跳转和「日志上限…」；状态栏实时显示采集状态、总行数、显示行数和速率。

手动选择的 `adb` / `idevicesyslog` 路径会记入 `QSettings`，下次启动或切换回该平台时自动填回。

## 搜索语法

| 写法 | 含义 | 示例 |
| --- | --- | --- |
| `a b` | 两个条件都满足（与） | `crash Nexus` |
| `a \| b`、`a OR b` | 满足其一（或） | `crash \| ANR` |
| `"a b"` | 锁定完整短语 | `"connection refused"` |
| `/re/`、`re:re` | 正则，默认忽略大小写 | `/timeout \d+ms/` |
| `-x`、`!x` | 排除 | `-tag:Test` |
| `tag:` / `t:` | 标签 | `tag:Camera` |
| `msg:` / `m:` / `message:` / `content:` / `text:` | 内容（含合并后的续行） | `msg:crash` |
| `app:` / `pkg:` / `package:` / `proc:` | 应用或包名 | `app:com.demo` |
| `pid:` | 进程号，支持列表与比较 | `pid:1234,5678`、`pid:>=10000` |
| `level:` / `lvl:` | 级别，支持列表与比较 | `level:E,F`、`level:>=W` |
| `time:` / `ts:` | 显示时间（`MM-DD HH:MM:SS.mmm`） | `time:10:00` |

- 裸条件（不带字段）匹配标签、应用/包名和内容三处，与旧版关键字行为一致。
- 引号与 `/正则/` 只在值开头生效，所以 `http://example.com/a`、`don't` 这类正文仍按字面搜索。
- 正则编译失败、`level:`/`pid:` 取值非法时，该条件被忽略，搜索框标红并在状态栏说明原因。
- 多条件过滤在 20 万行下约 80–120ms（输入有 350ms 防抖），回车可立即执行；纯正文/级别查询不依赖包名，PID 映射刷新只重绘进程列，不再整表重置。
- 历史记录在回车、搜索框失焦、切换平台或关闭窗口时写入（语法有误的查询不记录），重启后仍然保留。

## 搜索历史

- 最多保留最近 15 条，重复的查询会提到最前而不是新增一条。
- 三种选择方式：点搜索框最左侧的向下三角；在搜索框里输入任意字符后从下拉补全中选；按 `↓` 直接弹出列表（再配合 `↑`/`↓` + 回车）。
- 菜单底部「清空历史」一键清除。
- 记录保存在 `QSettings` 的 `search_history`，上次查询另存为 `search_last`；每次写入后立即 `sync()`，进程被强杀也不丢。
- 重启时把 `search_last` 填回搜索框并直接生效；清空搜索框再退出，则重启后保持空查询。
- 记录时机：回车、开始采集、关闭窗口；搜索框失焦只更新「上次查询」，不会把没打完的半截词塞进历史。
- 关闭窗口、⌘Q、终端 Ctrl+C 都会保存一次（`closeEvent` 之外再用 `aboutToQuit` 兜底）。

## 常用查询

- 搜索框里填好条件后，点左侧小三角 →「★ 保存当前查询…」，输入名称即可存下；空查询时该项为禁用态。
- 已保存的条目显示在菜单的「常用查询」分组里，点一下就套用；鼠标悬停可看完整条件。
- 同名（忽略大小写）再次保存会覆盖并提到最前，最多 20 条。
- 「管理常用查询…」可选中任一条确认删除；数据存在 `QSettings` 的 `saved_queries`（`名称<TAB>查询`）。

## iOS 说明

- 使用 `idevicesyslog --no-colors` 采集系统 syslog，格式：`Nov 27 17:38:03.453733 Process(Subsystem)[PID] <Level>: message`。
- 同时兼容 Apple Unified Logging 格式：`2026-11-27 17:38:03.453733+0800 App[123:456] <Notice>: message`。
- iOS 日志中的 `<private>` 是系统隐私脱敏结果，非本工具限制。
- 包名筛选在 iOS 下按日志中的进程名匹配，应用选择器会随采集自动填充已出现的进程；若需完整 Bundle ID，可后续接入 `ideviceinstaller -l` 做映射扩展。

## 打包可执行文件

```bash
python3 -m pip install -r requirements-build.txt
python3 scripts/build.py
```

打包细节集中在 `scripts/iPhoneLogcatTools.spec`，会自动裁剪用不到的 Qt 组件（QtQml / QtQuick / QtPdf / QtSvg / QtOpenGL / QtNetwork、多语言 translations、tls 与多余 imageformats 等），同时排除 `ssl` / `hashlib` 的 OpenSSL 依赖、未使用的 CJK 编解码器与 `unicodedata`，并对二进制做 strip。macOS 包体积从约 103MB 降到约 58MB（随 Python / PySide6 / PyInstaller 版本浮动），并写入图标与 `NSRequiresAquaSystemAppearance`。QtDBus 是 QtGui 的真实依赖，必须保留。

三个平台的产物各自独立构建：只保留当前平台的 Qt 平台插件（macOS `libqcocoa` / Windows `qwindows` / Linux `libqxcb`）和离屏插件（供 CI 自检查），不打包其他平台的插件；adb 也是运行时按当前系统下载对应的 Platform-Tools，不会把三份 SDK 都塞进包里。

CI 的冒烟测试会运行 `--version` 和 `--self-test`；后者在离屏模式真实构造 `QApplication` 与主窗口，可发现打包漏收 Qt 插件之类的问题，并且不会写入用户配置。

产物位置：

| 系统 | 路径 |
| --- | --- |
| macOS | `dist/iPhoneLogcatTools.app` |
| Windows | `dist\iPhoneLogcatTools.exe`（单文件） |
| Linux | `dist/iPhoneLogcatTools`（单文件） |

Windows / Linux 的产物是单个可执行文件，内部自带全部运行时与资源，不需要附带任何目录。单文件版启动时会把内容解压到系统临时目录，首次启动比目录版慢 1–2 秒；macOS 仍保留 `.app`，以便有正常的 Dock 图标和 Finder 体验。

产物未签名：macOS 首次打开如被 Gatekeeper 拦截，可右键 → 打开；Linux 需要系统已安装 GL / xcb 运行库。

## GitHub 自动构建与发布

`.github/workflows/build.yml` 会在 push / PR 时运行单元测试，并在 **macOS (arm64) / Windows (x64) / Linux (x86_64)** 上用 PyInstaller 打包，产物作为 Actions artifact 上传。

推送到 GitHub：

```bash
bash scripts/publish_github.sh <owner>/<repo>          # 默认私有仓库
bash scripts/publish_github.sh --public <owner>/<repo>
```

脚本会在缺少远程仓库时自动 `git init`、提交，并在装有 `gh` CLI 时直接创建仓库；没有 `gh` 时按提示添加 `origin` 后推送。

发布版本（自动创建 Release 并附上三平台压缩包）：

```bash
git tag v0.1.0
git push origin v0.1.0
```

## 目录结构

```
app/
├── core/
│   ├── adb.py            # adb 探测、设备列表、包名/应用列表解析
│   ├── ios.py            # libimobiledevice 探测与 iOS 设备列表
│   ├── log_entry.py      # Android / iOS 日志解析与时间戳归一化
│   ├── log_model.py      # 高性能日志模型、应用/级别/查询表达式过滤
│   ├── query.py          # 搜索查询解析（与/或/正则/取反/字段限定）
│   ├── saved_queries.py  # 常用查询的编解码与增删
│   ├── logcat_worker.py  # Android 采集任务（QThreadPool）
│   ├── ios_worker.py     # iOS 采集任务（QThreadPool）
│   └── tasks.py          # 保存、应用/包名解析与设备探测任务
├── ui/main_window.py     # 主窗口
└── main.py               # 入口
scripts/
├── build.py              # PyInstaller 本地打包
├── iPhoneLogcatTools.spec  # 打包配置（图标、Qt 组件裁剪、浅色外观）
├── pyinstaller_entry.py  # 打包入口
├── publish_github.sh     # 初始化并推送到 GitHub
└── bootstrap.py          # 环境自检与启动
assets/                   # 应用图标（icon.png / icon.icns / icon.ico）
.github/workflows/build.yml  # CI：测试 + 三平台打包 + Release
tests/test_core.py        # 日志解析、容量、过滤、PID 归属等核心测试
tests/test_query.py       # 搜索语法解析测试
tests/test_saved_queries.py  # 常用查询编解码测试
```

## 测试

```bash
python3 -m unittest discover -s tests -v
```

# lcdmuse

lcdmuse 可以把时间、CPU 和内存占用显示在机箱里的 USB 小屏上。你可以只看数据，也可以在同一块屏上养一只会吃饭、会打盹的桌宠。手边没有副屏，也能先在电脑上预览效果。

![副屏画面示例：左侧是桌宠，右侧是数据条](docs/images/preview.png)

## 先生成一张预览图

准备好 Git 和 Python 3.10 或更高版本，在终端运行下面四行命令。如果已经下载并解压了源码，直接在含有 `pyproject.toml` 的目录里运行最后两行即可。

```shell
git clone https://github.com/Phenix704/lcdmuse.git
cd lcdmuse
python -m pip install -e .
lcdmuse render --offline --theme deepsea --pet whale-girl --out out/preview.png
```

打开项目目录里的 **`out/preview.png`**，就能看到一张 960 × 480 的「深海月光」主题图，上面有当前时间、系统占用和桌宠。这一步只生成一张静态图，全程无需连接设备。

## 换个样子

主题决定背景和数据的摆放位置，桌宠可以单独开关。下面这条命令保留深海背景，只显示时间和系统数据。

```shell
lcdmuse render --offline --theme deepsea --pet none --out out/monitor.png
```

仓库还自带 `neon-harbor`（夜港霓虹）和 `bezel-mask`（侧栏蒙版）。把命令里的 `deepsea` 换成对应名字，就能预览另一套主题。用 `lcdmuse themes list` 和 `lcdmuse pets list` 可以查看本机有哪些主题和桌宠。

## 接上 USB 副屏

先确认屏幕型号和硬件版本。仓库带有 Turing Rev A/B/C/D、TURZX USB 和 WeAct A/B 的驱动。这些驱动默认不参与自动探测，项目尚未在真机上验证这些适配器。如果手头只有尺寸或分辨率，可以先对照[上游屏幕型号图鉴](https://github.com/mathoudebine/turing-smart-screen-python/wiki/Hardware-revisions)。

**1. 在项目目录里安装依赖，查看驱动列表。**

```shell
python -m pip install -e ".[tray,drivers]"
lcdmuse drivers list
```

列表里的 `id` 是驱动名。`available` 一栏显示软件能否加载这个驱动。下一步再检查驱动能否找到你的屏幕。

**2. 启用对应驱动并探测屏幕。** 以 Turing Rev A 为例，在项目根目录新建 `lcdmuse.yaml`，写入下面几行。如果文件已经存在，把对应条目加到现有的 `drivers` 下。

```yaml
drivers:
  turing_rev_a:
    enabled: true
```

插上屏幕，用刚启用的驱动查找设备。

```shell
lcdmuse probe --plugin turing_rev_a
```

如果输出里有设备名和分辨率，就可以启动控制面板。若只返回 `[]`，说明该驱动没有找到设备，先核对屏幕版本、驱动名和 USB 连接。使用其他型号时，把配置和命令里的 `turing_rev_a` 都换成对应驱动的 `id`。

**3. 启动控制面板，让画面持续更新。**

```shell
lcdmuse tray
```

托盘会在启动时探测所有已启用的驱动。如果同时接了两块由不同驱动管理的屏，可以在控制面板的设备列表里切换预览。只想启动其中一块时，用 `lcdmuse tray --plugin turing_rev_a` 指定驱动。想先在电脑上试用面板，可以运行 `lcdmuse tray --plugin simulated`。

在控制台左上角选择设备，右侧的「推帧上限」对当前设备生效。选择「自动（不限速）」后，每次驱动完成写入就准备下一帧。也可以选择固定 FPS，或输入自定义上限。设置会保存到该驱动的 `target_fps`，重启后继续使用。已有配置中的数字仍然有效。

预览下方的「实际推帧率」统计近期驱动成功写入的帧。USB 传输速度、画面内容和编码时间都会影响读数。面板自身的刷新率（Hz）需要由硬件报告或另行测量。

打开控制台后，每块屏会单独记录最近 60 秒的推帧曲线，切换设备可以来回对照。平均值按这段时间成功写入的总帧数计算，包含暂停时间。峰值取自采样到的最高推帧率。刷新网页会重新开始记录。

在「显示设置 → 切换桌宠」或托盘右键菜单的「切换桌宠」里选择角色。所有屏幕共用这一选择，切换时会自动显示桌宠，重启后仍然生效。只想暂时隐藏时，关闭「显示桌宠」即可。

### 画面里少了某项数据？

运行 `lcdmuse metrics --diagnose`。看 `values` 里有哪些实测值，`errors` 里有哪些系统计数器（psutil）报错。加上 `--catalog` 还能对照指标名称和单位。

例如，Windows 上的 `swap_memory` 报错时，只有交换区占用缺失，网速、磁盘和开机时长仍会更新。计数器恢复后，下一次采样就会重新显示这项数据。系统没有配置交换区时，这项数据也会缺席，但不会报错。

## 让 AI 控制屏幕（可选）

保持托盘程序运行，在支持 MCP 的 AI 客户端里添加一个本地服务。启动命令填 `lcdmuse`，参数填 `mcp` 和 `--stdio`。连接后可以直接说「把副屏主题换成夜港霓虹（neon-harbor）」或「看看副屏现在显示的画面」。如果客户端返回 `device_offline`，先确认托盘程序正在运行。

**让鲸鱼娘替 DSH 报信。** 克隆仓库后，运行 `dsh plugin --profile desktop add "link:<仓库绝对路径>/integrations/dsh"`，重新打开 DSH。遇到审批，她会在当前副屏举起「有个操作等你确认」的气泡。一轮任务结束或出错时也会报信。插件通过本机托盘发送固定短句。需要显示具体结果时，DSH 可以调用 MCP 工具 `lcd_pet_say`，例如 `{"kind":"done","text":"构建通过，安装包已经生成"}`。

## 自定义与开发

- 想换自己的底图或调整数据位置，见[主题说明](docs/THEMES.md)。
- 想保存默认主题、桌宠或给两块屏分别选主题，见[配置示例](lcdmuse.example.yaml)。
- 想画自己的桌宠，见[桌宠模板](pets/_template/README.md)。
- 想接入新型号或用脚本控制屏幕，见[开发指南](docs/AI-GUIDE.md)第 6 节（驱动）和第 9 节（MCP）。

lcdmuse 基于 [turing-smart-screen-python](https://github.com/mathoudebine/turing-smart-screen-python) 开发，代码采用 [GPL-3.0-or-later](LICENSE)。详见[相对上游的改动](docs/MODIFICATIONS.md)和[第三方项目与素材署名](docs/THIRD-PARTY.md)。

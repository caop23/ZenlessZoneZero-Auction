# 拍卖回放实验台

一个用于《绝区零》「拍卖大亨」的 Windows 本机回放工具。按帧核对录屏中的线索后，可以用藏品图鉴估算**盲盒内藏品总价值**，并随线索累积查看估价怎样变化。需要核对极端情况时，可以求满足棋盘规则与线索的价值上下界。

## 本机运行

### 环境依赖

需要 Windows、PowerShell 7（`pwsh`）、Python 3.12，以及能打开本机网页的浏览器。Python 依赖固定在 [`requirements.txt`](requirements.txt)。可以用 Python 自带的 `venv` 和 `pip` 安装，也可以沿用 uv。

截图文字识别另需 Tesseract OCR 和 `chi_sim`、`eng` 语言数据。用 `tesseract --list-langs` 检查语言包。若可执行文件未加入 PATH，可在「识别配置 → OCR 设置」填写完整路径。合成演示、手动录入和估价都可直接使用。[Tesseract 安装文档](https://tesseract-ocr.github.io/tessdoc/Installation.html)

### 安装与启动

在仓库根目录打开 PowerShell。仓库上两级已有 `work/` 时，脚本沿用该运行目录。其余情况使用仓库内的 `.runtime/`。

```powershell
$runtime = if (Test-Path '..\..\work' -PathType Container) { '..\..\work' } else { '.runtime' }
$venv = Join-Path $runtime 'auction-env'
$python = Join-Path $venv 'Scripts\python.exe'
```

已有可用的 `auction-env` 时直接运行启动脚本，原先用 uv 创建的环境也可复用。首次用标准 Python 工具安装时，确认 `python --version` 输出 3.12，再运行以下命令。用 Windows Python Launcher 选择解释器时，第一条命令可写成 `py -3.12 -m venv $venv`。

```powershell
python -m venv $venv
& $python -m pip install -r requirements.txt
```

已安装 uv 的协作者也可以用以下命令创建环境并安装同一份依赖。

```powershell
uv venv --python 3.12 $venv
uv pip install --python $python -r requirements.txt
```

运行启动脚本。它会打开 `http://127.0.0.1:8767/`，同一工作区已在该端口运行时会复用服务。

```powershell
.\start.ps1
```

可用 `-State` 指定会话 JSON、`-Port` 更改端口、`-NoBrowser` 跳过自动打开网页。使用自己管理的 Python 环境时，传入 `-Python` 和该环境的 `python.exe` 路径。相对路径以仓库根目录为基准。

### 从演示到实际录屏

保留或导出正在编辑的回放后，点击「载入演示」和「计算全部」。[合成演示](examples/demo.json)的最后一帧揭晓全部藏品，估价为 **2,550**。勾选「计算硬上下界」重算，可检查两端的合法盘面。

分析实录时，可在「藏品图鉴 → 导入图鉴 JSON」中选择仓库里的[图鉴快照](data/auction-catalog.json)，也可自行采集。核对目标场次的图鉴覆盖范围、价格和格形后，从录屏中选取个人线索购买、公共线索公示和珍贵线索拍卖的原始展示帧。标定过的 16:9 录屏可以自动选帧。逐帧核对线索正文、数值和关联格子，采用后确认定帧，再点击「计算全部」。归档可从「对局库」回看，原视频由浏览器本机解码。[使用手册](docs/使用手册.md)

## 估价算法

每帧使用截至该帧已确认并采用的线索。图鉴提供每件藏品的价格和格形。参考模型先从图鉴或适用的富豪场结算统计得到起始构成，再调整各类藏品的数量，使它们满足线索。将拟合后的数量乘以价格并求和，得到**参考估价**。

| 结果 | 回答的问题 | 模型怎样求 |
| --- | --- | --- |
| 参考估价 | 贴近起始构成时，整盘值多少？ | 线性规划拟合藏品数量，允许分数件。 |
| 情景范围 | 放宽拟合要求后，总价能变化多少？ | 只增加少量拟合代价，在连续模型中找最低和最高总价。 |
| 硬上下界 | 所有合规盘面的总价能低到、高到哪里？ | 搜索整数件数和实际摆放，限时内分别报告可证明的外界和已找到的可行盘面。 |

情景范围的覆盖率尚未校准。硬界适用于给定的候选图鉴、已采用线索与棋盘规则。[从一帧演示到模型与回测](docs/估价算法.md)

## 开发与验证

Python 使用上面的环境。前端为原生 HTML、CSS 和 JavaScript，浏览器直接加载源码。运行前端检查另需支持 `node --test` 的 Node.js。

开发时用独立端口和会话文件隔离写入。以下命令使用默认 Python 环境，实录工作区可以继续使用自己的端口。

```powershell
.\start.ps1 -Port 18767 -State .temp\dev\auction-lab-session.json -NoBrowser
```

打开 `http://127.0.0.1:18767/`。也可直接用环境中的 Python 运行模块。模块默认端口是 `8765`，下面显式指定开发端口与会话路径。

```powershell
& $python -m auction.server --port 18767 --state .temp\dev\auction-lab-session.json --no-browser
```

在另一个 PowerShell 窗口，从仓库根目录设置上文的 `$python` 并运行回归检查。

```powershell
& $python -m unittest discover -s tests
node --check ui/app.js
node --test tests/test_frame_picker.cjs
```

识别问题从同一原始画面复现，沿截图、OCR、结构化线索和 UI 定位。修改估价时，先用合成演示和 [`tests/test_valuation.py`](tests/test_valuation.py) 核对点值、情景范围和硬界。[模块结构与数据流](docs/模块结构与数据流.md) · [估价回测命令](docs/估价算法.md#回测)

### 本机数据

| 默认文件名 | 内容 |
| --- | --- |
| `auction-lab-session.json` | 当前回放、图鉴、识别配置与计算结果 |
| `auction-lab-library.sqlite3` | 分局归档、关键帧和校对结果 |
| `auction-lab-last-catalog.json` | 最近一次自动图鉴采集草稿 |

对局库和采集草稿与会话文件同目录。更新仓库图鉴时，从「藏品图鉴 → 导出图鉴 JSON」单独导出，核对后更新 `data/auction-catalog.json`。源录屏可放在 `recordings/`，截图、图鉴采集草稿和导出回放可放在 `private/`。这两个目录均由 Git 忽略。回放导出可能含关键帧截图、OCR 原文和录屏文件名。

游戏名称、商标及画面归相应权利人。估价供复盘参考，实际结算以游戏为准。

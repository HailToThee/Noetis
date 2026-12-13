# Noetis

Noetis 是一个本地优先的 AI 研究阅读器。直接阅读 PDF 原页，在原文上划线、做笔记、把回答放到页边；需要时选中文字翻译或问 AI。

[下载桌面版](https://github.com/HailToThee/Noetis/releases/latest) · [使用指南](docs/guide.md) · [贡献指南](CONTRIBUTING.md) · [English](README.en.md)

## 功能

- **PDF 原页阅读**：缩放、适合宽度、适合页面、目录、缩略图、页内搜索。
- **原文标注**：黄色 / 绿色 / 蓝色 / 粉色高亮、下划线、文字笔记。标注写入论文目录的 `reader.json`，缩放、翻页和重新渲染后仍然对齐。
- **页边笔记**：笔记和 AI 回答可以放到对应 PDF 页的右侧；页边空间不足时显示数量徽标，点击展开。
- **笔记面板**：右侧「笔记」标签汇总全部标注和 AI 边注，支持按颜色、类型筛选，跳转到对应页并闪烁定位。
- **划词翻译**：支持 LLM、百度、阿里、DeepL、Google 和自定义 HTTP API；翻译结果可以复制或继续追问。
- **问 AI**：按整篇论文或选中段落提问，每个对话使用独立线程；回答可以继续追问，也可以放回论文页边。
- **多标签桌面版**：标签页切换、关闭、新建；无边框顶栏集成窗口拖拽和最小化 / 最大化 / 关闭按钮。
- **文献库**：导入 PDF、arXiv 编号、DOI 或网页链接；分类 / 文件夹、标签、搜索、排序、引用导出和 Zotero 导入。
- **本地优先**：论文、笔记、对话和设置都保存在本机数据目录；只有翻译和提问时，相关内容才会发送给你选择的模型。
- **应用内更新**：安装版从 [HailToThee/Noetis Releases](https://github.com/HailToThee/Noetis/releases) 检查更新。

## 安装

从 [Releases](https://github.com/HailToThee/Noetis/releases/latest) 下载对应平台的安装包：

- Windows：`Noetis-Setup-x.x.x.exe`
- macOS（Apple 芯片）：`Noetis-x.x.x-arm64.dmg`
- Linux：`Noetis-x.x.x.AppImage`

Windows 安装包目前没有代码签名，首次运行可能出现 SmartScreen「未知发布者」提示，选择「更多信息 → 仍要运行」即可。

## 从源码运行

需要 Python 3.10+。桌面版还需要 Node.js 22+。

```bash
git clone https://github.com/HailToThee/Noetis.git
cd Noetis

python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e .

# 浏览器模式
.venv/bin/python -m noetis serve --port 8765

# 桌面模式（需要先安装 Node 依赖）
npm ci
npm start
```

Windows 也可以双击 `start.cmd`，macOS / Linux 运行 `./start.sh`。

## 数据位置

- Windows 安装版：安装目录下的 `data\` 文件夹
- macOS / Linux：`~/Noetis/`
- 从源码运行：项目目录下的 `library/` 和 `config.json`

在「设置 → 云文献库」中可以把文献库迁移到其他磁盘或网盘同步文件夹。

## 开发

```bash
# Python 单元测试
python -m unittest discover tests -v

# 桌面与 Web 测试
node --test tests/web/test_*.cjs tests/desktop/test_*.cjs

# 构建桌面安装包
npm run dist
```

构建 Windows 安装包需要在 Windows x64 环境或 GitHub Actions 的 `windows-latest` 上执行，因为 PyInstaller 后端不能从 Linux 交叉编译。

## 许可

MIT License。第三方依赖和字体继续遵循各自许可证。

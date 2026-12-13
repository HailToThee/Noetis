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

## 配置模型

Noetis 本身不带模型。翻译和问 AI 使用你在「设置 → 模型」里添加的 CLI 或 API。

### 使用 OpenCode CLI

1. 安装并登录 OpenCode，确认终端里可以直接运行：
   ```bash
   opencode --version
   opencode models
   ```
2. 打开「设置 → 模型」→「添加模型」→ 选择 **OpenCode CLI**。
3. 填写：
   - **命令**：默认 `opencode`；不在 PATH 里时填完整路径。
   - **模型**：填写 `provider/model`，可以运行 `opencode models` 查看；留空使用 OpenCode 默认模型。
   - **额外参数**：可选，多个参数用空格分隔。
   - **超时**：长论文可以适当加大，默认 1200 秒。
4. 保存后，在模型卡片上选择「设为翻译」或「设为问 AI 默认」。

OpenCode 复用本机登录态，不需要在 Noetis 里再填 API Key。

### 使用 OpenAI 兼容 API

适合 OpenAI、DeepSeek、智谱、阿里云百炼、Kimi、硅基流动、OpenRouter、Groq、Ollama、LM Studio，以及 OpenCode 类似的 OpenAI 兼容网关。

1. 打开「设置 → 模型」→「添加模型」→ 选择 **API 接口**。
2. 选择服务商；没有预设时选 **自定义地址**。
3. 填写：
   - **接口地址（base URL）**：例如
     ```text
     https://api.openai.com/v1
     https://api.deepseek.com
     https://openrouter.ai/api/v1
     http://127.0.0.1:11434/v1      # Ollama
     http://127.0.0.1:1234/v1       # LM Studio
     https://your-gateway.example/v1
     ```
   - **接口格式**：
     - `Chat Completions（通用）`：`/chat/completions`，大多数兼容接口使用这个。
     - `Responses（OpenAI 新接口）`：`/responses`，仅服务端支持时选择。
   - **API Key**：本地 Ollama / LM Studio 可以留空。
   - **模型**：填写模型 ID，或点「获取模型列表」从接口读取。
   - **翻译时发送 PDF 原页图像**：只有支持视觉输入的模型才需要勾选。
4. 保存后，点模型卡片选择「设为翻译」或「设为问 AI 默认」。

API Key 只保存在本机，界面上显示为打码值；不同接口地址的 Key 分开保存。切换接口地址时不会把旧 Key 带到新地址。

### 使用本地 CS/AI 英中模型

Noetis 内置「本地 CS/AI 英中 (CPU)」引擎，用本地服务做英译中划词翻译，不需要联网或 API Key。模型权重在 [HuggingFace](https://huggingface.co/HailToThee/Noetis-CSAI-EN-ZH)，国内可以用[百度网盘](https://pan.baidu.com/s/1WUcFqudRE9CRBzUpq82zGg)（提取码 `ritw`）；代码和训练说明在 [GitHub](https://github.com/HailToThee/csai-desd-v1)。

1. 安装并启动本地服务：

   ```bash
   python3 -m venv ~/.local/share/noetis-csai/venv
   ~/.local/share/noetis-csai/venv/bin/pip install -U pip
   ~/.local/share/noetis-csai/venv/bin/pip install "csai-desd-translator[hf] @ git+https://github.com/HailToThee/csai-desd-v1.git"
   ~/.local/share/noetis-csai/venv/bin/csai-serve --host 127.0.0.1 --port 8766
   ```

   首次启动会自动下载模型（约 253MB）。国内网络可以加 `HF_ENDPOINT=https://hf-mirror.com`。

2. 打开「设置 → 模型 → 翻译」，在「划词翻译引擎」中选择 **本地 CS/AI 英中 (CPU)**，服务地址填 `http://127.0.0.1:8766`。
3. 选中英文段落，点「翻译」。

只支持英译中；服务未启动时会提示本地翻译服务没有响应。模型权重仅限非商业研究使用，许可证和地区限制见[模型卡](https://huggingface.co/HailToThee/Noetis-CSAI-EN-ZH)。

### 配置示例

| 服务 | base URL | 接口格式 | 备注 |
| --- | --- | --- | --- |
| OpenAI | `https://api.openai.com/v1` | Responses | 需要 API Key |
| DeepSeek | `https://api.deepseek.com` | Chat Completions | 需要 API Key |
| OpenRouter | `https://openrouter.ai/api/v1` | Chat Completions | 需要 API Key |
| Ollama | `http://127.0.0.1:11434/v1` | Chat Completions | 本机运行，Key 留空 |
| LM Studio | `http://127.0.0.1:1234/v1` | Chat Completions | 本机运行，Key 留空 |
| OpenCode 兼容网关 | `https://your-host/v1` | Chat Completions | 按网关实际支持的格式选择 |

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

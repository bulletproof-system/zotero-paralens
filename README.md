<p align="center">
  <img src="addon/content/icons/paralens-icon-96.png" width="96" height="96" alt="ParaLens" />
</p>

<h1 align="center">ParaLens</h1>

<p align="center">在 Zotero 中翻译整篇 PDF，并排阅读原文与译文，悬停即可定位对应段落。</p>

<p align="center">
  <a href="https://github.com/bulletproof-system/zotero-paralens/releases/latest"><img src="https://img.shields.io/github/v/release/bulletproof-system/zotero-paralens?style=flat-square" alt="最新版本" /></a>
  <a href="https://github.com/bulletproof-system/zotero-paralens/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/bulletproof-system/zotero-paralens/ci.yml?branch=main&amp;style=flat-square&amp;label=CI" alt="CI" /></a>
  <a href="https://github.com/bulletproof-system/zotero-paralens/releases"><img src="https://img.shields.io/github/downloads/bulletproof-system/zotero-paralens/total?style=flat-square" alt="下载量" /></a>
  <a href="https://zoteroplugins.org/p/zotero-paralens"><img src="https://zoteroplugins.org/badge/zotero-paralens.svg" alt="Zotero Plugins grade" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue?style=flat-square" alt="AGPL-3.0-or-later" /></a>
</p>

<p align="center">
  <a href="https://github.com/bulletproof-system/zotero-paralens/releases/latest"><strong>下载插件</strong></a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/backend-setup.md">配置指南</a> ·
  <a href="https://github.com/bulletproof-system/zotero-paralens/issues">反馈问题</a>
</p>

## 功能特色

- **中英全文互译**：BabelDOC 在本机解析和排版 PDF。ParaLens 将译文保存为新的 Zotero 附件，保留原文和批注。
- **双向段落对照**：在两个 Zotero 原生阅读器窗口中并排阅读。悬停原文或译文，另一侧自动定位并高亮对应段落，也可对照图内文字和能唯一匹配的栅格图片。
- **批量翻译**：多选 PDF 后一次加入队列，按顺序处理。可分别设置翻译并发数和每秒请求上限。
- **跨设备阅读**：通过 Zotero 文件同步保存原文、译文和段落映射，在另一台设备上继续对照阅读。

## 快速开始

### 1. 安装插件

从 [GitHub Releases](https://github.com/bulletproof-system/zotero-paralens/releases/latest) 下载 `zotero-paralens.xpi`。在 Zotero 中打开 **工具 → 插件**，点击齿轮菜单，选择 **从文件安装插件…**，然后选中下载的 XPI 文件。

推荐使用 Zotero 10。已测试环境为 Windows / Zotero 10.0.3，详见[兼容性说明](docs/compatibility.md)。

### 2. 配置翻译服务

1. [安装 uv](https://docs.astral.sh/uv/getting-started/installation/)，在 Zotero 的 **设置 → ParaLens** 中点击 **重新检测 uv**。
2. 选择 **BabelDOC**，点击 **安装后端**。uv 会下载 Python 环境和依赖，首次翻译时后端还可能下载布局模型和字体。
3. 选择翻译 API，填写 **API Key** 和 **模型 ID**。插件内置 OpenAI、DeepSeek、OpenRouter、OpenCode Zen 和 OpenCode Go，也支持兼容 OpenAI Chat Completions 的自定义服务（如 LiteLLM）。
4. 选择原文和译文语言，点击 **保存设置**。默认从英文翻译为简体中文。

使用自定义服务时，**API Base URL** 填写基础地址，例如 `https://api.example.com/v1`。远程服务使用 HTTPS，本机回环地址也支持 HTTP。

### 3. 翻译第一篇文献

选中一份带有文本层的 PDF，右键选择 **ParaLens：翻译 PDF**，确认后开始翻译。单篇翻译完成后，ParaLens 会导入译文 PDF 和段落映射 JSON，并打开双语对照。下次阅读时，右键原文附件，选择 **ParaLens：打开双语对照**。

也可以直接选中只含一份 PDF 的文献条目。条目下有多个 PDF 时，请选中要翻译的附件。如果无法用鼠标选中文字，请先用 OCR 工具为扫描件添加文本层。

## 双语阅读

| 操作         | 方法                                                      |
| ------------ | --------------------------------------------------------- |
| 定位对应段落 | 在原文或译文中悬停，另一侧会滚动到匹配位置并高亮          |
| 锁定高亮     | 点击段落，移开鼠标后高亮仍会保留；再次点击或按 `Esc` 解锁 |
| 同步滚动     | 在右侧 ParaLens 面板或阅读器浮动控件中开启，默认关闭      |
| 恢复窗口布局 | 在任一侧的 ParaLens 面板中点击 **重新并排窗口**           |
| 独立阅读     | 点击 **停止双语对照**，两个 PDF 窗口都会保留              |

同步滚动优先按对应段落定位。遇到没有匹配段落的区域，阅读器会按页面比例滚动。

## 翻译任务

右键选择 **ParaLens：翻译任务队列**，或从阅读器右侧面板打开队列，查看进度和处理结果。

- **取消**：可以取消排队中或正在翻译的任务。已发送的 API 请求仍可能计费。
- **重新开始**：沿用原任务的设置，从头翻译并再次调用 API。重启 Zotero 后，中断的任务由你手动重新开始。
- **部分完成**：点击 **打开保留译文** 查看已生成的 PDF。可对照的段落仍支持高亮，已有的完整译文仍是默认对照。
- **删除任务**：移除失败或已取消的队列记录，保留 Zotero 附件。

### 性能与补译

以下选项位于 **设置 → ParaLens**，保存后对新加入队列的任务生效。

| 设置                 | 默认值 | 说明                                                              |
| -------------------- | ------ | ----------------------------------------------------------------- |
| 翻译并发数           | 4      | 单份 PDF 内同时进行的翻译请求数，范围 1–16                        |
| 每秒最多发起请求数   | 2      | 每秒启动的请求数上限，范围 1–10；遇到限流时可调低                 |
| 自动补译疑似漏译段落 | 关闭   | 英译中时默认只检查漏译。开启后每段最多补译两次，会增加 API 调用量 |

## 隐私与存储

PDF 解析和排版在本机完成，待译文本会发送到你选择的 API 服务，费用按服务商的计费规则计算。API Key 由 Zotero 凭据管理器保存在本机。启用 Zotero 文件同步后，译文和映射附件会上传到你配置的存储服务。

### 临时文件清理

从当前源码构建的插件会自动清理 Zotero 配置目录下的 `paralens-jobs`。译文 PDF 和映射附件导入并通过校验后，插件会删除临时副本。部分完成的任务仅保留诊断信息，取消的任务在后端退出后清理。每次启动时，插件会清理已满 7 天的诊断信息和未生成译文的失败任务文件。

要释放历史任务占用的空间，请在队列空闲时点击 **设置 → ParaLens → 清理临时文件**。插件会核对历史译文及映射附件，保留未确认入库的译文和状态不明的作业。点击 **打开作业目录** 可查看保留的文件。清理操作不影响 Zotero 附件和队列记录。

## 常见问题

**Zotero 检测不到 uv，怎么办？**

在终端运行 `where.exe uv`（Windows）或 `which uv`（macOS / Linux），将可执行文件的绝对路径填入 **uv 路径**，再点击 **重新检测 uv**。

**后端加载失败，怎么办？**

在设置中点击 **检测后端**。如果依赖加载失败，等翻译队列空闲后点击 **重新安装后端**。更多排查步骤见[后端安装与 API 配置](docs/backend-setup.md)。

**换电脑后需要重新翻译吗？**

无需重新翻译。安装 ParaLens，等待 Zotero 下载原文 PDF、译文 PDF 和映射 JSON，再打开双语对照。只有在新设备上发起翻译时，才需要安装 uv、配置后端和 API Key。

## 开发与贡献

构建插件需要 Node.js 22.13 或更高版本及 npm。在仓库根目录运行：

```bash
npm ci
npm run build
npm run test:unit
npm run lint:check
```

安装包输出到 `.scaffold/build/zotero-paralens.xpi`。Python 后端使用 uv 和 Python 3.12，环境配置与测试命令见[开发指南](doc/development.md)。

- [项目架构](docs/project-architecture.md) · [双语阅读器](docs/native-reader-architecture.md) · [Python 后端](backend/README.md) · [测试样本](fixtures/README.md)
- 通过 [Issues](https://github.com/bulletproof-system/zotero-paralens/issues) 报告问题或提出建议。报告问题时请附操作系统、Zotero 和插件版本、复现步骤及脱敏后的错误信息。
- 欢迎提交 [Pull Request](https://github.com/bulletproof-system/zotero-paralens/pulls)。请说明改动目的、使用场景和测试结果。

## 致谢

感谢 [Zotero](https://www.zotero.org/)、[BabelDOC](https://github.com/funstory-ai/BabelDOC)、[Zotero Plugin Template](https://github.com/windingwind/zotero-plugin-template) 和 [Zotero Plugin Toolkit](https://github.com/windingwind/zotero-plugin-toolkit) 的开发者与贡献者。

## 许可证

ParaLens 采用 [AGPL-3.0-or-later](LICENSE) 许可证。详见[第三方许可声明](THIRD_PARTY_NOTICES.md)和[源码分发说明](docs/source-distribution.md)。

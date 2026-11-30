# 知据 v0.6 · 论文证据工作台（Zhiju Evidence Workbench）

面向科研写作与综述核查的「论点—证据—脚注」三方对账工作台（2026 Qoder 高校创造力大赛 StudyHack 赛道参赛作品）。

## 核心功能
- **PDF 原文划选留痕**：在原文阅读器中划选句子收藏为证据，自动锚定 PDF 页码、印刷页码与字符区间。
- **论点—证据绑定**：为每个论点挂载支持/反驳/背景证据并记录判断理由。
- **Word 脚注核对**：核查文稿每条脚注是否真正被已收藏的原文证据覆盖，防止 AI 幻觉引文或误引。
- **期刊公告反查**：支持撤稿、更正、恢复声明的待办反查与报告记录。

## 技术路径（Architecture & Technical Path）
- **后端服务层**：Python 3.13 + FastAPI (`0.142.2`) + Uvicorn (`0.54.0`) + Pydantic (`2.13.5`) 构建 REST API 与本地工作台服务。
- **文档解析与文本匹配**：基于 `PyMuPDF (1.28.2)` 解析 PDF 原文与页码坐标；使用 `RapidFuzz (3.14.6)` 实现划选片段与脚注文本的模糊对齐校验。
- **文献检索与元数据接入**：集成 `rispy`（RIS 导入导出）、`pyalex`（OpenAlex 检索）、`habanero`（Crossref API）与 `httpx`。
- **前端工作台**：原生 HTML/CSS/JavaScript (`web/workbench.html`, `workbench.js`) 实现无构建依赖的三栏证据对账界面。
- **质量保障与回归基线**：内置 `tests/`（141 项后端单元测试）、Playwright 浏览器 E2E 验收（36/36 通过）以及 `local/legacy_parity.py`（v0.5↔v0.6 315 条双实例回放对照，0 回归）。

## 本地运行与验收
详见 `交付说明.md` 与 `运维手册.md`。

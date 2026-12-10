# 任务附件类型 → 预览模式 的回归清单（docs/19 §3.23.9.1）

> 背景（真实 bug，2026-12-10 用户实测）：**任务附件里的 `.txt` 点开只有「下载」，看不到内容**。
> 原因：`AttachmentList.toPreviewDoc()` 构造的伪 `ProjectDocument` 把 `kind` **写死成 `'preview'`**，
> 而 `DocPreviewDialog.resolveMode()` 判定文本走的是 `isTextKind()`（即 `kind === 'editable'`）→
> 一律掉进 `unsupported`（"该格式暂不支持在线预览，请下载"）。
>
> 这条链路上有三个**互相独立**、任一没对上就"看起来只支持下载"的判据：
>
> | 判据 | 位置 | 缺失后果 |
> |---|---|---|
> | `attachKind()` | `utils/docIcon.ts` | 返回 `download` → 连「预览」按钮都不出现，直接下载 |
> | `kind = 'editable'` | `AttachmentList.toPreviewDoc()` | `isTextKind()` 为 false → 弹窗显示 unsupported |
> | `render = 'server_html'` | 同上 | xlsx/docx 不会被送进 `loadSheets()` → unsupported |
>
> **改任何一处都要跑本清单**。改完可用下面的方式自检（不需要浏览器）：

```python
# backend/.venv 里跑：用 tsc 编译 utils/docIcon.ts，按 resolveMode 的分支顺序模拟
# 期望输出（2026-12-10 实测）：
#   运维日志.txt   attachKind=text     kind=editable  render=editable    => mode=text
#   说明.md        attachKind=text     kind=editable  render=editable    => mode=text
#   数据.sql       attachKind=text     kind=editable  render=editable    => mode=text
#   config.json    attachKind=text     kind=editable  render=editable    => mode=text
#   台账.xlsx      attachKind=sheet    kind=preview   render=server_html => mode=sheet
#   方案.docx      attachKind=docx     kind=preview   render=server_html => mode=doc
#   试卷.pdf       attachKind=pdf      kind=preview   render=native      => mode=blob
#   归档.zip       attachKind=download kind=preview   render=native      => mode=unsupported(仅下载)
#   汇报.pptx      attachKind=download kind=preview   render=native      => mode=unsupported(仅下载)
```

## 四类附件入口都要过一遍

问题描述 / 子任务 / 处理记录 / 建单弹窗 四处都渲染 `AttachmentList`，但**只有问题描述那一处**
传了父级受控预览；另外三处的"点文件名"走的是组件内部提示。**四处的 type→mode 判定是同一份代码**，
所以本清单通过即四处都对。

## 后端侧（`GET /files/{id}/raw`）

txt 走 `/raw` → `blob.text()`，不进 `/render/html`。
`/render/html` 对 txt **故意**返回 `TYPE_NOT_SUPPORTED`（那不是它的职责），
**前端不能因为这个就判定"不能预览"** —— 这也是本 bug 的一个诱因：两条路径各管一类格式，别串了。

回归：`backend/tests/test_task_attachment_render.py`（Word/Excel/CSV 服务端渲染）、
`backend/tests/test_task_attachment_preview.py`（`/raw` 鉴权与头）。

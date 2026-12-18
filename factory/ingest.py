from __future__ import annotations

from pathlib import Path
from typing import List

import docx
import fitz
from PIL import Image

DOC_EXTS = {".md", ".txt", ".pdf", ".docx"}
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def extract_text_from_file(path: Path) -> str:
    path = Path(path)
    ext = path.suffix.lower()
    if ext in {".md", ".txt"}:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    if ext == ".pdf":
        doc = fitz.open(path)
        try:
            pages: List[str] = []
            for idx, page in enumerate(doc, start=1):
                pages.append(f"### 第 {idx} 页\n{page.get_text('text').strip()}")
            return "\n\n".join(pages)
        finally:
            doc.close()
    if ext == ".docx":
        d = docx.Document(str(path))
        paras = [p.text.strip() for p in d.paragraphs if p.text.strip()]
        for table in d.tables:
            for row in table.rows:
                seen_tc = set()
                cells: List[str] = []
                for c in row.cells:
                    if c._tc in seen_tc:
                        continue
                    seen_tc.add(c._tc)
                    cells.append(c.text.strip().replace("\n", " "))
                if any(cells):
                    paras.append(" | ".join(cells))
        return "\n\n".join(paras)
    return ""


def ingest_project_inputs(project_dir: Path) -> Path:
    project_dir = Path(project_dir).resolve()
    inputs_dir = project_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    doc_sections: List[str] = []
    image_rows: List[str] = []

    for item in sorted(inputs_dir.rglob("*")):
        if not item.is_file():
            continue
        if any(part.startswith(".") for part in item.relative_to(inputs_dir).parts):
            continue
        rel = item.relative_to(project_dir).as_posix()
        ext = item.suffix.lower()
        if ext in DOC_EXTS:
            body = extract_text_from_file(item)
            doc_sections.append(f"## 文档素材：`{rel}`\n\n{body}")
        elif ext in IMG_EXTS:
            with Image.open(item) as im:
                w, h = im.size
            image_rows.append(f"- `{rel}` — 分辨率 `{w}x{h}`")
        elif ext in {".pptx", ".ppt"}:
            doc_sections.append(
                f"## PPT 素材：`{rel}`\n\n> 检测到 PPT 文件，可使用 `python3 -m factory.cli ingest-ppt {item} --project {project_dir}` 启动原版画面直录导入。"
            )

    lines = [
        f"# 素材解析摘要（{project_dir.name}）",
        "",
        "## 可用图片资产清单",
        *(image_rows if image_rows else ["- （暂无独立图片素材）"]),
        "",
        "## 提取的文档内容",
        *(doc_sections if doc_sections else ["（inputs/ 目录下暂无文档文件）"]),
        "",
    ]
    out_path = project_dir / "ingested_context.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path

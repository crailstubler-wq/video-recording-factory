from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import httpx

MAX_HTML_BYTES = 5 * 1024 * 1024  # 5 MiB safety cap
MAX_REDIRECTS = 5
_WEBXTRACT_AVAILABLE: Optional[bool] = None
_SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "aside", "form", "button", "iframe"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def _probe_webxtract() -> bool:
    global _WEBXTRACT_AVAILABLE
    if _WEBXTRACT_AVAILABLE is not None:
        return _WEBXTRACT_AVAILABLE
    node_bin = shutil.which("node")
    if not node_bin:
        _WEBXTRACT_AVAILABLE = False
        return False
    try:
        ver_out = subprocess.check_output([node_bin, "-v"], text=True, timeout=2).strip()
        m = re.match(r"v?(\d+)", ver_out)
        if not m or int(m.group(1)) < 20:
            _WEBXTRACT_AVAILABLE = False
            return False
        res = subprocess.run(
            [
                node_bin,
                "--input-type=module",
                "-e",
                "import('webxtract').then(() => process.exit(0)).catch(() => process.exit(1));",
            ],
            capture_output=True,
            timeout=3,
        )
        _WEBXTRACT_AVAILABLE = res.returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        _WEBXTRACT_AVAILABLE = False
    return _WEBXTRACT_AVAILABLE


def _extract_via_webxtract(html: str, url: str) -> Optional[Dict[str, Any]]:
    if not _probe_webxtract():
        return None
    node_bin = shutil.which("node")
    if not node_bin:
        return None
    script = (
        "import fs from 'node:fs';"
        "import { extract } from 'webxtract';"
        "const payload = JSON.parse(fs.readFileSync(0, 'utf8'));"
        "const res = await extract(payload.html, { url: payload.url || undefined, formats: ['text', 'markdown'] });"
        "process.stdout.write(JSON.stringify(res || {}));"
    )
    try:
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", script],
            input=json.dumps({"html": html, "url": url}),
            text=True,
            capture_output=True,
            timeout=10,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        data = json.loads(proc.stdout)
        if not isinstance(data, dict):
            return None
        md = str(data.get("markdown") or "").strip()
        txt = str(data.get("text") or "").strip()
        if not md and not txt:
            return None
        authors = data.get("authors") or data.get("author") or []
        if isinstance(authors, str):
            authors = [a.strip() for a in re.split(r"[,;，；]", authors) if a.strip()]
        images = [str(u).strip() for u in (data.get("images") or []) if str(u).strip()]
        code_blocks = [str(c).strip() for c in (data.get("code_blocks") or []) if str(c).strip()]
        return {
            "title": str(data.get("title") or "").strip(),
            "authors": list(authors),
            "published_at": str(data.get("published_at") or data.get("date") or "").strip(),
            "markdown": md or txt,
            "text": txt or _strip_markdown(md),
            "images": images,
            "code_blocks": code_blocks,
            "backend": "webxtract",
        }
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _strip_markdown(md: str) -> str:
    txt = re.sub(r"```[\s\S]*?```", lambda m: m.group(0).strip("`").strip(), md)
    txt = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", txt)
    txt = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", txt)
    txt = re.sub(r"^#{1,6}\s+", "", txt, flags=re.MULTILINE)
    txt = re.sub(r"^>\s?", "", txt, flags=re.MULTILINE)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _clean_ws(s: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", s).strip()


class _ArticleHTMLParser(HTMLParser):
    def __init__(self, base_url: str = "", *, target_container: Optional[str] = None) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.target_container = target_container  # "article" | "main" | None
        self.in_target = target_container is None
        self.target_depth = 0
        self.skip_stack: List[str] = []
        self.in_title_tag = False
        self.title_tag_buf: List[str] = []
        self.meta_title = ""
        self.authors: List[str] = []
        self.published_at = ""
        self.h1_title = ""
        self.in_header = False
        self.header_depth = 0

        self.active_heading: Optional[int] = None
        self.active_p = False
        self.active_li = False
        self.list_stack: List[str] = []
        self.ol_counters: List[int] = []
        self.active_blockquote = False
        self.active_pre = False
        self.active_tr = False
        self.tr_cells: List[str] = []
        self.cell_buf: List[str] = []
        self.in_cell = False
        self.cur_buf: List[str] = []
        self.pre_buf: List[str] = []
        self.pre_lang = ""

        self.blocks: List[str] = []
        self.images: List[str] = []
        self.code_blocks: List[str] = []
        self.seen_images: set[str] = set()
        self.article_found = False
        self.main_found = False

    def _can_emit(self) -> bool:
        if self.skip_stack:
            return False
        if not self.in_target:
            return False
        if self.in_header and self.target_container is None:
            return False
        return True

    def _flush_inline(self) -> None:
        if self.active_heading is not None:
            txt = _clean_ws("".join(self.cur_buf))
            if txt:
                if self.active_heading == 1 and not self.h1_title:
                    self.h1_title = txt
                level = max(1, min(4, self.active_heading))
                self.blocks.append(f"{'#' * level} {txt}")
            self.active_heading = None
            self.cur_buf = []
        elif self.active_li:
            txt = _clean_ws("".join(self.cur_buf))
            if txt:
                if self.list_stack and self.list_stack[-1] == "ol" and self.ol_counters:
                    self.ol_counters[-1] += 1
                    prefix = f"{self.ol_counters[-1]}."
                else:
                    prefix = "-"
                indent = "  " * max(0, len(self.list_stack) - 1)
                self.blocks.append(f"{indent}{prefix} {txt}")
            self.active_li = False
            self.cur_buf = []
        elif self.active_blockquote:
            txt = _clean_ws("".join(self.cur_buf))
            if txt:
                self.blocks.append(f"> {txt}")
            self.active_blockquote = False
            self.cur_buf = []
        elif self.active_p:
            txt = _clean_ws("".join(self.cur_buf))
            if txt:
                self.blocks.append(txt)
            self.active_p = False
            self.cur_buf = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "article":
            self.article_found = True
        elif t == "main":
            self.main_found = True

        # Metadata extraction works regardless of target container
        if t == "title":
            self.in_title_tag = True
            return
        if t == "meta":
            name = (attr_map.get("name") or "").lower()
            prop = (attr_map.get("property") or "").lower()
            content = attr_map.get("content", "").strip()
            if content:
                if prop in ("og:title",) or name in ("twitter:title",):
                    if not self.meta_title:
                        self.meta_title = content
                elif name == "author" or prop == "article:author":
                    for part in re.split(r"[,;，；]", content):
                        p = part.strip()
                        if p and p not in self.authors:
                            self.authors.append(p)
                elif prop == "article:published_time" or name in ("pubdate", "date", "dc.date"):
                    if not self.published_at:
                        self.published_at = content
            return
        if t == "time":
            dt = attr_map.get("datetime", "").strip()
            if dt and not self.published_at:
                self.published_at = dt

        if self.target_container is not None and t == self.target_container:
            if not self.in_target:
                self.in_target = True
                self.target_depth = 1
                return
            else:
                self.target_depth += 1
        elif self.in_target and self.target_container is not None and t not in _VOID_TAGS:
            pass

        if t == "header" and not self.skip_stack:
            self.in_header = True
            self.header_depth += 1
            return

        if t in _SKIP_TAGS:
            if t not in _VOID_TAGS:
                self.skip_stack.append(t)
            return

        if not self._can_emit():
            return

        if t == "img":
            raw_src = attr_map.get("src", "").strip()
            if raw_src and not raw_src.lower().startswith("data:"):
                resolved = urljoin(self.base_url, raw_src) if self.base_url else raw_src
                if resolved.lower().startswith(("http://", "https://")) and resolved not in self.seen_images:
                    self.seen_images.add(resolved)
                    self.images.append(resolved)
                    alt = _clean_ws(attr_map.get("alt", ""))
                    self._flush_inline()
                    self.blocks.append(f"![{alt}]({resolved})")
            return

        if t == "br":
            if self.active_pre:
                self.pre_buf.append("\n")
            elif self.in_cell:
                self.cell_buf.append(" ")
            elif self.active_p or self.active_li or self.active_blockquote or self.active_heading:
                self.cur_buf.append(" ")
            return

        if t == "pre":
            self._flush_inline()
            self.active_pre = True
            self.pre_buf = []
            self.pre_lang = ""
            return
        if t == "code" and self.active_pre:
            cls = attr_map.get("class", "")
            lm = re.search(r"(?:language|lang)-([A-Za-z0-9_+-]+)", cls)
            if lm:
                self.pre_lang = lm.group(1)
            return

        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush_inline()
            self.active_heading = int(t[1])
            self.cur_buf = []
        elif t == "ul":
            self._flush_inline()
            self.list_stack.append("ul")
            self.ol_counters.append(0)
        elif t == "ol":
            self._flush_inline()
            self.list_stack.append("ol")
            self.ol_counters.append(0)
        elif t == "li":
            self._flush_inline()
            self.active_li = True
            self.cur_buf = []
        elif t == "blockquote":
            self._flush_inline()
            self.active_blockquote = True
            self.cur_buf = []
        elif t == "p":
            self._flush_inline()
            self.active_p = True
            self.cur_buf = []
        elif t == "tr":
            self._flush_inline()
            self.active_tr = True
            self.tr_cells = []
        elif t in ("td", "th") and self.active_tr:
            self.in_cell = True
            self.cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title_tag = False
            return

        if self.skip_stack:
            if t == self.skip_stack[-1]:
                self.skip_stack.pop()
            elif t in self.skip_stack:
                while self.skip_stack and self.skip_stack.pop() != t:
                    pass
            return

        if t == "header" and self.in_header:
            self.header_depth = max(0, self.header_depth - 1)
            if self.header_depth == 0:
                self.in_header = False
            return

        if self.target_container is not None and t == self.target_container and self.in_target:
            self._flush_inline()
            self.target_depth -= 1
            if self.target_depth <= 0:
                self.in_target = False
                self.target_depth = 0
            return

        if not self._can_emit():
            return

        if t == "pre" and self.active_pre:
            code_txt = "".join(self.pre_buf).strip("\n")
            if code_txt.strip():
                self.code_blocks.append(code_txt)
                lang = self.pre_lang
                self.blocks.append(f"```{lang}\n{code_txt}\n```")
            self.active_pre = False
            self.pre_buf = []
            self.pre_lang = ""
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush_inline()
        elif t == "li":
            self._flush_inline()
        elif t in ("ul", "ol"):
            self._flush_inline()
            if self.list_stack:
                self.list_stack.pop()
            if self.ol_counters:
                self.ol_counters.pop()
        elif t == "blockquote":
            self._flush_inline()
        elif t == "p":
            self._flush_inline()
        elif t in ("td", "th") and self.in_cell:
            self.tr_cells.append(_clean_ws("".join(self.cell_buf)))
            self.in_cell = False
            self.cell_buf = []
        elif t == "tr" and self.active_tr:
            if any(self.tr_cells):
                self.blocks.append("| " + " | ".join(self.tr_cells) + " |")
            self.active_tr = False
            self.tr_cells = []

    def handle_data(self, data: str) -> None:
        if self.in_title_tag:
            self.title_tag_buf.append(data)
            return
        if not self._can_emit():
            return
        if self.active_pre:
            self.pre_buf.append(data)
        elif self.in_cell:
            self.cell_buf.append(data)
        elif self.active_heading is not None or self.active_li or self.active_blockquote or self.active_p:
            self.cur_buf.append(data)
        else:
            txt = _clean_ws(data)
            if txt and len(txt) >= 2:
                self.cur_buf.append(data)
                self.active_p = True

    def finalize(self) -> Dict[str, Any]:
        self._flush_inline()
        # Deduplicate consecutive identical blocks
        deduped: List[str] = []
        for blk in self.blocks:
            b = blk.strip()
            if not b:
                continue
            if deduped and deduped[-1] == b:
                continue
            deduped.append(b)
        markdown = "\n\n".join(deduped).strip()
        title = self.meta_title or self.h1_title or _clean_ws("".join(self.title_tag_buf))
        return {
            "title": title,
            "authors": self.authors,
            "published_at": self.published_at,
            "markdown": markdown,
            "text": _strip_markdown(markdown),
            "images": self.images,
            "code_blocks": self.code_blocks,
            "backend": "python_fallback",
        }


def extract_html_article(html: str, *, url: str = "") -> Dict[str, Any]:
    """Extract clean article Markdown/text/metadata from HTML (optional `webxtract`, stdlib fallback)."""
    raw = str(html or "")
    if not raw.strip():
        return {
            "title": "",
            "authors": [],
            "published_at": "",
            "markdown": "",
            "text": "",
            "images": [],
            "code_blocks": [],
            "backend": "python_fallback",
        }

    wx = _extract_via_webxtract(raw, url)
    if wx is not None:
        return wx

    # First pass checks whether <article> or <main> exists while capturing document metadata.
    full_parser = _ArticleHTMLParser(base_url=url, target_container=None)
    full_parser.feed(raw)
    full_parser.close()
    full_res = full_parser.finalize()

    chosen = full_res
    for container in ("article", "main"):
        if (container == "article" and full_parser.article_found) or (container == "main" and full_parser.main_found):
            sub = _ArticleHTMLParser(base_url=url, target_container=container)
            sub.feed(raw)
            sub.close()
            sub_res = sub.finalize()
            if len(sub_res["text"]) >= 20 or len(sub_res["code_blocks"]) > 0:
                chosen = {
                    **sub_res,
                    "title": full_res["title"] or sub_res["title"],
                    "authors": full_res["authors"] or sub_res["authors"],
                    "published_at": full_res["published_at"] or sub_res["published_at"],
                }
                break
    return chosen


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _validate_url_safe(url: str) -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        raise ValueError("URL 不能为空")
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"仅支持 http/https 链接，拒绝协议: {scheme or 'unknown'}")
    if parsed.username or parsed.password:
        raise ValueError("出于安全限制，拒绝包含账号密码的 URL")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL 缺少有效主机名")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError(f"出于安全限制，禁止抓取本地地址: {host}")

    # Direct IP literal check
    try:
        ip_lit = ipaddress.ip_address(host)
    except ValueError:
        ip_lit = None
    if ip_lit is not None:
        if _is_forbidden_ip(ip_lit):
            raise ValueError(f"出于安全限制，禁止抓取内网或保留 IP 地址: {host}")
        return cleaned

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"无法解析域名 {host}: {exc}") from None
    if not infos:
        raise ValueError(f"域名 {host} 未返回任何可用 IP 地址")

    for info in infos:
        sockaddr = info[4]
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            raise ValueError(f"解析到无效 IP 地址: {ip_str}") from None
        if _is_forbidden_ip(ip_obj):
            raise ValueError(f"出于安全限制，禁止抓取解析到内网或本地 IP 的地址: {host} -> {ip_str}")
    return cleaned


def _safe_filename(title: str, url: str) -> str:
    seed = (title or "").strip() or Path(urlsplit(url).path).stem or "web_article"
    slug = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9_-]+", "_", seed).strip("_")[:48]
    if not slug:
        slug = "web_article"
    short_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:6]
    return f"{slug}_{short_hash}.md"


def _atomic_write_text(dst: Path, content: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def fetch_and_extract_url(
    url: str,
    project_dir: Path,
    *,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Fetch a public HTTP/HTTPS webpage safely (SSRF-guarded) and save extracted Markdown into `inputs/`."""
    pdir = Path(project_dir).resolve()
    current_url = _validate_url_safe(url)
    final_url = current_url
    html_bytes = bytearray()
    encoding = "utf-8"

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; VideoRecordingFactory/1.0)",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
    }

    with httpx.Client(timeout=timeout, follow_redirects=False, headers=headers) as client:
        for _hop in range(MAX_REDIRECTS + 1):
            with client.stream("GET", current_url) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location", "").strip()
                    if not location:
                        raise RuntimeError(f"网页重定向缺少 Location 响应头 (HTTP {resp.status_code})")
                    current_url = _validate_url_safe(urljoin(current_url, location))
                    final_url = current_url
                    continue
                if resp.status_code >= 400:
                    raise RuntimeError(f"抓取网页失败: HTTP {resp.status_code}")
                content_type = (resp.headers.get("content-type") or "").lower()
                if content_type and ("text/" not in content_type and "html" not in content_type and "xml" not in content_type):
                    raise ValueError(f"不支持的响应内容类型: {content_type}")
                encoding = resp.encoding or "utf-8"
                html_bytes.clear()
                for chunk in resp.iter_bytes():
                    html_bytes.extend(chunk)
                    if len(html_bytes) > MAX_HTML_BYTES:
                        raise ValueError("网页体积超过 5 MiB 上限，已中止抓取")
                final_url = str(resp.url)
                break
        else:
            raise RuntimeError("网页重定向次数过多（超过 5 次）")

    try:
        html_text = html_bytes.decode(encoding, errors="replace")
    except LookupError:
        html_text = html_bytes.decode("utf-8", errors="replace")

    extracted = extract_html_article(html_text, url=final_url)
    if not extracted["markdown"] and not extracted["text"]:
        raise ValueError("未能从该网页中提取到有效正文内容")

    inputs_dir = pdir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    base_name = _safe_filename(extracted["title"], final_url)
    dst = inputs_dir / base_name
    stem = dst.stem
    counter = 2
    while dst.exists():
        dst = inputs_dir / f"{stem}_{counter}.md"
        counter += 1

    meta_lines = [
        "---",
        f"title: {json.dumps(extracted['title'], ensure_ascii=False)}",
        f"source_url: {json.dumps(final_url, ensure_ascii=False)}",
    ]
    if extracted["authors"]:
        meta_lines.append(f"authors: {json.dumps(extracted['authors'], ensure_ascii=False)}")
    if extracted["published_at"]:
        meta_lines.append(f"published_at: {json.dumps(extracted['published_at'], ensure_ascii=False)}")
    meta_lines.append(f"extractor: {extracted['backend']}")
    meta_lines.append("---")
    meta_lines.append("")
    if extracted["title"] and not extracted["markdown"].lstrip().startswith("# "):
        meta_lines.append(f"# {extracted['title']}")
        meta_lines.append("")
    meta_lines.append(extracted["markdown"])
    meta_lines.append("")
    _atomic_write_text(dst, "\n".join(meta_lines))

    return {
        **extracted,
        "url": final_url,
        "saved_file": dst.relative_to(pdir).as_posix(),
    }

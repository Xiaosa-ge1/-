"""网页抓取与入库（2026-11-27）。

把「一个 URL」变成「知识库里的一篇 .md」：抓正文 → 转 Markdown → 走已有的
向量入库 → 在 `kb_documents` 记下来源。

🔴 三条硬约束：
1. **只允许 http/https，且解析后不能落在内网/回环** —— 这个接口能替用户发请求，
   不做限制就是一个 SSRF 跳板；重定向每一跳都重新校验。
2. **先抓取与解析成功，再动旧数据** —— 同 URL 覆盖更新时，抓取失败绝不能
   先把旧切片删了。
3. 入库失败时把解析结果落盘，响应里给出路径；否则用户只看到「失败」，
   重试还得再抓一遍。
"""
from __future__ import annotations

import hashlib
import io
import ipaddress
import os
import re
import socket
import uuid
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, NavigableString
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.core.logger_handler import logger
from app.models.kb_folder import KBDocument, KBFolder
from app.utils.path_tool import get_abstract_path

#: 单次抓取上限。2MB 足够一篇长文；再大基本是图片站或前端 bundle。
MAX_HTML_BYTES = 2 * 1024 * 1024
#: 入库正文上限（字符）。超过这个量的网页多半是小说/文档站，截断避免切出几万片。
MAX_ARTICLE_CHARS = 200_000
#: 喂给模型的正文上限。头尾都要，中间省略。
MODEL_TEXT_LIMIT = 12_000

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_DROP_TAGS = (
    "script", "style", "noscript", "nav", "footer", "aside", "header",
    "form", "iframe", "svg", "canvas", "button",
)
_DROP_MARKERS = ("comment", "sidebar", "related", "share", "advert", "recommend")
_BLOCK_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "blockquote", "table"]
_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def normalize_url(url: str) -> str:
    """补协议、去片段。空串直接拒绝。"""
    text = (url or "").strip()
    if not text:
        raise ValueError("缺少网址")
    # 显式写了协议就只认 http/https；没写才补 https。
    # 不能一律「不匹配 http 就加前缀」——那会把 ftp://x 变成 https://ftp://x。
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        if text.split("://", 1)[0].lower() not in ("http", "https"):
            raise ValueError("只支持 http/https 网址")
    else:
        text = "https://" + text.lstrip("/")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("只支持 http/https 网址")
    return parsed._replace(fragment="").geturl()


def assert_public_url(url: str) -> None:
    """拒绝内网 / 回环 / 链路本地 / 元数据地址（纯函数，便于单测）。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("网址缺少主机名")
    if host in ("localhost", "localhost.localdomain"):
        raise ValueError("不允许访问本机地址")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ValueError(f"域名解析失败：{host}") from exc

    for info in infos:
        raw_ip = info[4][0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(f"不允许访问内网地址：{raw_ip}")


async def fetch_page(url: str) -> tuple[str, str, str]:
    """抓取网页，返回 (最终地址, HTML, content-type)。重定向逐跳校验。"""
    current = normalize_url(url)
    headers = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        for _ in range(5):
            assert_public_url(current)
            resp = await client.get(current, headers=headers)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    raise ValueError("重定向缺少 Location")
                current = urljoin(current, location)
                continue
            if resp.status_code >= 400:
                raise ValueError(f"对方返回 HTTP {resp.status_code}")
            ctype = resp.headers.get("content-type", "")
            if "html" not in ctype.lower() and "text" not in ctype.lower():
                raise ValueError(f"不是网页（{ctype or '未知类型'}）")
            raw = resp.content[:MAX_HTML_BYTES]
            return str(resp.url), raw.decode(resp.encoding or "utf-8", errors="replace"), ctype
    raise ValueError("重定向次数过多")


def _inline_text(el, base_url: str) -> str:
    """把一行内的文本连同链接/加粗转成 Markdown。"""
    parts: list[str] = []
    for child in el.children:
        if isinstance(child, NavigableString):
            parts.append(str(child))
            continue
        name = (child.name or "").lower()
        if name == "a":
            href = child.get("href")
            label = child.get_text(" ", strip=True)
            if href and label:
                parts.append(f"[{label}]({urljoin(base_url, href)})")
            else:
                parts.append(label)
        elif name in ("strong", "b"):
            parts.append(f"**{child.get_text(' ', strip=True)}**")
        elif name in ("em", "i"):
            parts.append(f"*{child.get_text(' ', strip=True)}*")
        elif name == "code":
            parts.append(f"`{child.get_text()}`")
        elif name == "br":
            parts.append("\n")
        else:
            parts.append(_inline_text(child, base_url))
    return "".join(parts)


def _table_markdown(table, base_url: str) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [
            re.sub(r"\s+", " ", _inline_text(cell, base_url)).strip()
            for cell in tr.find_all(["th", "td"])
        ]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return "\n".join(lines)


def html_to_markdown(container, base_url: str) -> str:
    """按文档顺序把块级元素转成 Markdown。表格单独处理，避免单元格重复输出。"""
    blocks: list[str] = []
    for el in container.find_all(_BLOCK_TAGS):
        if el.find_parent("table") is not None and el.name != "table":
            continue
        name = el.name
        if name == "table":
            piece = _table_markdown(el, base_url)
        elif name == "pre":
            code = el.get_text()
            piece = f"```\n{code.strip()}\n```" if code.strip() else ""
        elif name == "li":
            text = re.sub(r"\s+", " ", _inline_text(el, base_url)).strip()
            piece = f"- {text}" if text else ""
        elif name == "blockquote":
            text = re.sub(r"\s+", " ", _inline_text(el, base_url)).strip()
            piece = "\n".join("> " + line for line in text.splitlines()) if text else ""
        elif name.startswith("h") and len(name) == 2 and name[1].isdigit():
            text = re.sub(r"\s+", " ", _inline_text(el, base_url)).strip()
            piece = f"## {text}" if text else ""
        else:
            text = re.sub(r"\s+", " ", _inline_text(el, base_url)).strip()
            piece = text
        if piece and (not blocks or blocks[-1] != piece):
            blocks.append(piece)
    return "\n\n".join(blocks)


def extract_article(html: str, base_url: str) -> dict:
    """从 HTML 里取标题与正文 Markdown。"""
    soup = BeautifulSoup(html, "lxml")
    title = ""
    og = soup.find("meta", attrs={"property": "og:title"})
    if og and og.get("content"):
        title = str(og["content"]).strip()
    if not title and soup.title and soup.title.string:
        title = soup.title.string.strip()
    if not title:
        h1 = soup.find("h1")
        title = h1.get_text(" ", strip=True) if h1 else ""

    for tag in soup(_DROP_TAGS):
        tag.decompose()
    for tag in soup.find_all(True):
        marker = f"{' '.join(tag.get('class') or [])} {tag.get('id') or ''}".lower()
        if any(word in marker for word in _DROP_MARKERS):
            tag.decompose()

    candidates = soup.find_all(["article", "main"])
    if candidates:
        container = max(candidates, key=lambda el: len(el.get_text(" ", strip=True)))
    else:
        divs = soup.find_all(["div", "section"])
        container = max(divs, key=lambda el: len(el.get_text(" ", strip=True))) if divs else soup
    body = html_to_markdown(container, base_url)
    return {"title": title or "网页", "markdown": body, "chars": len(body)}


def make_filename(title: str, url: str) -> str:
    """标题 + URL 短 hash。同 URL 稳定，改标题也不会撞名。"""
    clean = _BAD_NAME_CHARS.sub(" ", title or "").strip()
    clean = re.sub(r"\s+", " ", clean)[:60].strip() or "网页"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    return f"{clean}-{digest}.md"


def truncate_for_model(text: str, limit: int = MODEL_TEXT_LIMIT) -> str:
    """头尾保留，中间省略。网页正文常常「开头是废话、结尾是结论」。"""
    body = (text or "").strip()
    if len(body) <= limit:
        return body
    head = int(limit * 0.75)
    tail = limit - head
    return f"{body[:head]}\n\n（中间省略 {len(body) - limit} 字）\n\n{body[-tail:]}"


class WebCaptureService:
    async def save_web_page(
        self,
        db: AsyncSession,
        user_id: str,
        url: str,
        title: str | None = None,
        text: str | None = None,
        folder_id: str | None = None,
    ) -> dict:
        from app.rag.vector_store import VectorStoreService
        from app.services.knowledge_service import get_knowledge_service

        url = normalize_url(url)

        if folder_id:
            exists = (
                await db.execute(
                    select(KBFolder.id).where(
                        KBFolder.user_id == user_id, KBFolder.id == folder_id
                    )
                )
            ).scalar_one_or_none()
            if not exists:
                raise ValueError("目标文件夹不存在")

        existing = (
            await db.execute(
                select(KBDocument).where(
                    KBDocument.user_id == user_id, KBDocument.source_url == url
                )
            )
        ).scalar_one_or_none()

        # ① 先拿到正文：抓取失败绝不往下走
        if text and text.strip():
            body = text.strip()
            final_url = url
            title = (title or "").strip() or (existing.filename.rsplit("-", 1)[0] if existing else "")
        else:
            final_url, html, _ctype = await fetch_page(url)
            parsed = extract_article(html, final_url)
            body = parsed["markdown"]
            title = (title or parsed["title"]).strip()

        if not body.strip():
            raise ValueError("这个页面没有可读正文（可能是纯图片、视频，或需要登录）")
        body = body[:MAX_ARTICLE_CHARS]
        title = title or "网页"

        filename = existing.filename if existing else make_filename(title, url)
        markdown = f"# {title}\n\n来源：{url}\n\n{body}\n"
        data = markdown.encode("utf-8")

        # ② 解析成功后才删旧切片
        if existing:
            await VectorStoreService().delete_by_filename(user_id, filename, True)

        upload = UploadFile(file=io.BytesIO(data), size=len(data), filename=filename)
        try:
            await get_knowledge_service().handle_add_vector_single(upload, user_id)
            # 🔴 上传接口对「切分内容为空」是静默跳过并返回成功的（嵌入模型没就绪时
            # 就会这样）。这里必须回查索引，否则会给用户一个空的知识库条目。
            indexed = await VectorStoreService().get_user_documents(user_id)
            if not any(str(item.get("filename")) == filename for item in indexed):
                raise ValueError("入库失败：索引里没有这篇文档（嵌入模型可能还没就绪），请稍后重试")
        except Exception:
            dump_dir = os.path.join(get_abstract_path("logs"), "web_capture")
            os.makedirs(dump_dir, exist_ok=True)
            dump_path = os.path.join(dump_dir, filename)
            with open(dump_path, "wb") as fh:
                fh.write(data)
            logger.error(f"【网页入库】{url} 入库失败，正文已存 {dump_path}", exc_info=True)
            raise

        # ③ 归属行 upsert
        if existing:
            existing.source_kind = "web"
            existing.folder_id = folder_id
        else:
            db.add(
                KBDocument(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    filename=filename,
                    folder_id=folder_id,
                    source_url=url,
                    source_kind="web",
                )
            )
        await db.commit()
        logger.info(f"【网页入库】{url} → {filename}（{len(body)} 字）")
        return {
            "filename": filename,
            "title": title,
            "url": url,
            "chars": len(body),
            "updated": bool(existing),
        }


web_capture_service = WebCaptureService()

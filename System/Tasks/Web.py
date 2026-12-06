"""
Reading a web page or a PDF in full, public addresses only (port of Mark LVII's core/tasks/web.py).

A search result is a snippet, and a report written from snippets is a report about headlines. This fetches
the page itself and reduces it to its text: the title, the headings and the paragraphs, without scripts,
menus or footers.

FetchDocument() returns the text itself; the research runner keeps it, so a quote a model attributes to a
page can be checked against what the page said. FormatPage() is the tool's answer: the same text, cut to size
and wrapped as untrusted content (Brain/Outcome.Untrusted).

PUBLIC ADDRESSES ONLY
    The URL comes from a model that has been reading pages written by strangers. A page can tell it to "fetch
    http://192.168.1.1/admin" (the user's router), a service on this laptop, Ryu Link, or a Tailscale address
    (100.64.0.0/10), and the result would land in the agent's context. So every address, and every redirect
    along the way, is resolved first and refused unless every address it resolves to is globally routable.
    Redirects are followed by hand for exactly that reason: a public page that redirects inward is inward.

    It is a boundary, not a sandbox: a hostname that resolves differently the second time it is looked up
    could still slip through. It closes the easy and the accidental case, which is the one that happens.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlparse

from Brain import Outcome

MAX_BYTES = 6_000_000           # a page larger than this is not an article
MAX_PDF_BYTES = 20_000_000
MAX_REDIRECTS = 4
TIMEOUT = 20
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class Refused(ValueError):
    """The address may not be fetched."""


class FetchError(RuntimeError):
    """The address was allowed, but nothing readable came back."""


def IsPublicIp(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(text).split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified):
        return False
    return bool(ip.is_global)        # also refuses 100.64.0.0/10 (carrier NAT, Tailscale)


def CheckUrl(url: str, resolve=None) -> str:
    """The URL if it may be fetched; raises Refused with a reason otherwise."""
    resolve = resolve or socket.getaddrinfo
    url = str(url or "").strip()
    parts = urlparse(url)
    if parts.scheme not in ("http", "https"):
        raise Refused("only http and https addresses can be read")
    host = parts.hostname
    if not host:
        raise Refused("the address has no host")
    if parts.username or parts.password:
        raise Refused("addresses with a user name or password in them are not read")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise Refused("the address has an invalid port") from None
    try:
        infos = resolve(host, port)
    except (socket.gaierror, UnicodeError, OSError):
        raise Refused(f"'{host}' does not resolve") from None
    if not infos:
        raise Refused(f"'{host}' does not resolve")
    for info in infos:
        if not IsPublicIp(info[4][0]):
            raise Refused(f"'{host}' points at a local or private network address")
    return url


def _TextFromHtml(raw: bytes, encoding: str | None) -> tuple[str, str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw, "html.parser", from_encoding=encoding)
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:300]
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header",
                     "aside", "form", "iframe", "button"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    lines = []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "th", "pre", "blockquote"]):
        text = el.get_text(" ", strip=True)
        if not text:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            lines.append(f"\n## {text}")
        elif el.name == "li":
            lines.append(f"- {text}")
        else:
            lines.append(text)
    body = "\n".join(lines).strip()
    if len(body) < 200:                     # pages that are not built from <p>
        body = root.get_text("\n", strip=True)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return title, body


def _TextFromPdf(data: bytes) -> str:
    import pdfplumber

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
        fh.write(data)
        tmp = Path(fh.name)
    try:
        out = []
        with pdfplumber.open(str(tmp)) as pdf:
            for page in pdf.pages[:40]:
                out.append(page.extract_text() or "")
        return "\n\n".join(out).strip()
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _Get(url: str):
    import requests
    return requests.get(url, headers={"User-Agent": _UA, "Accept-Language": "*"},
                        timeout=TIMEOUT, allow_redirects=False, stream=True)


def FetchDocument(url: str, get=None, resolve=None) -> dict:
    """{"url": final address, "title", "text"}. Raises Refused or FetchError.
    `get` and `resolve` are for tests (a requests-like getter, and getaddrinfo)."""
    get = get or _Get
    current = CheckUrl(url, resolve)
    resp = None
    try:
        for _ in range(MAX_REDIRECTS + 1):
            resp = get(current)
            if getattr(resp, "is_redirect", False) or resp.status_code in (301, 302, 303, 307, 308):
                nxt = resp.headers.get("Location")
                resp.close()
                if not nxt:
                    raise FetchError("the site redirected to nowhere")
                current = CheckUrl(urljoin(current, nxt), resolve)      # checked again, every hop
                continue
            break
        else:
            raise FetchError("too many redirects")
    except (Refused, FetchError):
        raise
    except Exception as e:
        raise FetchError(f"could not load the page ({type(e).__name__})") from None

    if resp.status_code >= 400:
        resp.close()
        raise FetchError(f"the site answered {resp.status_code}")

    ctype = (resp.headers.get("Content-Type") or "").lower()
    limit = MAX_PDF_BYTES if "pdf" in ctype or current.lower().endswith(".pdf") else MAX_BYTES
    chunks, size = [], 0
    try:
        for chunk in resp.iter_content(65536):
            size += len(chunk)
            if size > limit:
                break
            chunks.append(chunk)
    except Exception as e:
        raise FetchError(f"the download broke off ({type(e).__name__})") from None
    finally:
        resp.close()
    data = b"".join(chunks)
    encoding = getattr(resp, "encoding", None)

    try:
        if "pdf" in ctype or data[:5] == b"%PDF-":
            title, body = "", _TextFromPdf(data)
        elif "html" in ctype or b"<html" in data[:2000].lower():
            title, body = _TextFromHtml(data, encoding)
        elif ctype.startswith("text/") or "json" in ctype or "xml" in ctype:
            title, body = "", data.decode(encoding or "utf-8", errors="replace")
        else:
            raise FetchError(f"not a readable page ({ctype or 'unknown type'})")
    except FetchError:
        raise
    except Exception as e:
        raise FetchError(f"could not read the content ({type(e).__name__})") from None

    body = body.strip()
    if not body:
        raise FetchError("the page has no readable text (it may need a browser)")
    return {"url": current, "title": title, "text": body}


def FormatPage(doc: dict, max_chars: int = 15_000) -> str:
    try:
        max_chars = max(2_000, min(40_000, int(max_chars or 15_000)))
    except (TypeError, ValueError):
        max_chars = 15_000
    body = doc["text"]
    text = f"URL: {doc['url']}\nTITLE: {doc.get('title') or ''}\n\n{body[:max_chars]}"
    if len(body) > max_chars:
        text += f"\n\n[page truncated at {max_chars} of {len(body)} characters]"
    return Outcome.Untrusted("web", text)

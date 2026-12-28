"""Open My Verizon in a real browser so you can sign in and download bill PDFs."""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

import platformdirs

BILL_URL = "https://www.verizon.com/digital/nsa/secure/ui/bill/viewbill/"
SIGN_IN_HOSTS = ("secure.verizon.com", "login.verizon.com")
_CHANNELS = ("chrome", "msedge", "chromium")
_PDF_BUTTON_RE = re.compile(
    r"(?:download|save|view).{0,20}(?:pdf|bill|statement)|pdf statement", re.I
)
_VIEW_BILL_RE = re.compile(r"view\s+bill|bill\s+details|view\s+statement|see\s+bill", re.I)


def default_profile_dir() -> Path:
    return Path(platformdirs.user_data_dir("verizon-tracker", appauthor=False)) / "browser-profile"


def _signed_in(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if host in SIGN_IN_HOSTS or not (host == "verizon.com" or host.endswith(".verizon.com")):
        return False
    return parts.path.startswith("/digital/nsa/secure")


def _safe_filename(name: str, fallback: str) -> str:
    cleaned = Path(unquote(name)).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("._")
    if not cleaned:
        cleaned = fallback
    return cleaned if cleaned.lower().endswith(".pdf") else f"{cleaned}.pdf"


def _filename_from_response(url: str, headers: dict[str, str], index: int) -> str:
    disposition = headers.get("content-disposition", "")
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disposition, re.I)
    if match:
        return _safe_filename(match.group(1), f"verizon_bill_{index:02d}.pdf")
    date_match = re.search(r"startMonthDate=(\d{2})/(\d{2})/(\d{4})", url)
    if date_match:
        mm, dd, yyyy = date_match.groups()
        return f"MyBill_{mm}.{dd}.{yyyy}.pdf"
    return _safe_filename(urlsplit(url).path, f"verizon_bill_{index:02d}.pdf")


def _looks_like_pdf_url(url: str) -> bool:
    low = url.lower()
    return "bill_pdfdoc" in low or urlsplit(low).path.endswith(".pdf")


@contextmanager
def _browser_context(profile_root: Path):
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as pw:
        context, missing = None, None
        for channel in _CHANNELS:
            profile = profile_root / channel
            profile.mkdir(parents=True, exist_ok=True)
            try:
                context = pw.chromium.launch_persistent_context(
                    str(profile),
                    channel=None if channel == "chromium" else channel,
                    headless=False,
                    accept_downloads=True,
                    no_viewport=True,
                )
                break
            except Error as exc:
                if "not found" not in str(exc) and "doesn't exist" not in str(exc):
                    raise
                missing = exc
        if context is None:
            raise RuntimeError(
                "No usable browser found. Install Google Chrome or Microsoft Edge, "
                f"or run `playwright install chromium`. ({str(missing).splitlines()[0]})"
            )
        try:
            yield context
        finally:
            try:
                context.close()
            except Error:
                pass


def _wait_for_sign_in(context, timeout: float = 15 * 60):
    from playwright.sync_api import Error

    deadline = time.monotonic() + timeout
    previous = None
    while time.monotonic() < deadline:
        pages = [p for p in context.pages if not p.is_closed()]
        if not pages:
            return None
        current = next((p for p in pages if _signed_in(p.url)), None)
        if current is not None and current is previous:
            return current
        previous = current
        try:
            pages[0].wait_for_timeout(1500)
        except Error:
            pass
    return None


def login() -> bool:
    """Open My Verizon so you can sign in once (including 2FA). Never stores passwords."""
    with _browser_context(default_profile_dir()) as context:
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(BILL_URL, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(2000)
        if _signed_in(page.url):
            return True
        print("Sign in to My Verizon in the browser window. It closes once you are in.")
        return _wait_for_sign_in(context) is not None


def _try_click_pdf(page) -> bool:
    """Attempt to navigate to the bill PDF and click 'Download PDF'."""
    from playwright.sync_api import Error

    for pattern in (_PDF_BUTTON_RE, _VIEW_BILL_RE):
        for role in ("button", "link"):
            locator = page.get_by_role(role, name=pattern)
            try:
                if locator.count() > 0 and locator.first.is_visible():
                    locator.first.click(timeout=5_000)
                    if pattern is _PDF_BUTTON_RE:
                        return True
                    page.wait_for_timeout(3000)
                    for sub_role in ("button", "link"):
                        pdf_loc = page.get_by_role(sub_role, name=_PDF_BUTTON_RE)
                        if pdf_loc.count() > 0 and pdf_loc.first.is_visible():
                            pdf_loc.first.click(timeout=5_000)
                            return True
                    return False
            except Error:
                continue
    return False


def download_bills(out_dir: Path, *, wait_for_more: bool = False, timeout: float = 10 * 60) -> list[Path]:
    """Open the My Verizon billing page and save downloaded/opened PDF statements to `out_dir`."""
    from playwright.sync_api import Error

    out_dir = Path(out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    seen_bytes: set[int] = set()
    fetched_urls: set[str] = set()
    pending_pdf_urls: list[tuple[str, dict[str, str]]] = []

    def record(path: Path) -> None:
        size = path.stat().st_size
        if size > 0 and size not in seen_bytes:
            seen_bytes.add(size)
            saved.append(path)
            print(f"Saved {path}")

    def fetch_pdf_url(context, url: str, headers: dict[str, str] | None = None) -> bool:
        """Download a PDF URL directly using the signed-in browser context's cookies.

        Chrome's built-in PDF viewer consumes document response streams so
        `response.body()` often fails when a PDF opens inline in a new tab.
        """
        if not url.startswith(("http://", "https://")) or url in fetched_urls:
            return False
        fetched_urls.add(url)
        try:
            api_resp = context.request.get(url, timeout=60_000)
            if not api_resp.ok:
                return False
            body = api_resp.body()
            resp_headers = {**dict(headers or {}), **api_resp.headers}
        except Error:
            return False
        if not body.startswith(b"%PDF"):
            return False
        target = out_dir / _filename_from_response(url, resp_headers, len(saved) + 1)
        if not (target.exists() and target.stat().st_size == len(body)):
            target.write_bytes(body)
        record(target)
        return True

    def on_download(download) -> None:
        target = out_dir / _safe_filename(download.suggested_filename, f"verizon_bill_{len(saved) + 1:02d}.pdf")
        try:
            download.save_as(str(target))
            record(target)
        except Error as exc:
            print(f"Could not save download: {exc}")

    def on_response(response) -> None:
        content_type = response.headers.get("content-type", "").lower()
        is_pdf = ("application/pdf" in content_type or _looks_like_pdf_url(response.url)) and response.status == 200
        if not is_pdf:
            return
        try:
            body = response.body()
        except Error:
            body = b""
        if body.startswith(b"%PDF"):
            target = out_dir / _filename_from_response(response.url, response.headers, len(saved) + 1)
            if not (target.exists() and target.stat().st_size == len(body)):
                target.write_bytes(body)
            fetched_urls.add(response.url)
            record(target)
            return
        # Queue for `context.request.get()` in the main loop (avoids re-entering Playwright inside callbacks).
        if response.url not in fetched_urls:
            pending_pdf_urls.append((response.url, dict(response.headers)))

    with _browser_context(default_profile_dir()) as context:
        context.on("response", on_response)
        for page in context.pages:
            page.on("download", on_download)
        context.on("page", lambda p: p.on("download", on_download))

        page = context.pages[0] if context.pages else context.new_page()
        page.goto(BILL_URL, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3000)

        if not _signed_in(page.url):
            print("Sign in to My Verizon in the browser window to continue.")
            page = _wait_for_sign_in(context)
            if page is None:
                return saved
            page.goto(BILL_URL, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(4000)

        _try_click_pdf(page)

        if wait_for_more:
            print("Click Download/View PDF for each bill you want, then close the browser window.")
        else:
            print("Waiting for the bill PDF (click Download/View PDF if it does not start on its own)...")

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pages = [p for p in context.pages if not p.is_closed()]
            if not pages:
                break
            while pending_pdf_urls:
                pdf_url, pdf_headers = pending_pdf_urls.pop(0)
                fetch_pdf_url(context, pdf_url, pdf_headers)
            for tab in pages:
                if _looks_like_pdf_url(tab.url):
                    fetch_pdf_url(context, tab.url)
            if saved and not wait_for_more:
                pages[0].wait_for_timeout(500)
                break
            try:
                pages[0].wait_for_timeout(1000)
            except Error:
                break
    return saved

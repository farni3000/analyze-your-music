from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time

from .browser_fetch import (
    _detect_chrome_major,
    _kill_orphan_chrome,
    _prepare_chromedriver,
    _remove_profile_dir,
)


def _write_pages(output_path: str, pages: list[dict[str, str]]) -> None:
    temp_path = output_path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(pages, file, ensure_ascii=False)
    os.replace(temp_path, output_path)


def _worker(
    urls: list[str],
    output_path: str,
    headless: bool,
    timeout_seconds: int,
    ready_marker: str,
) -> None:
    import traceback

    error_text = ""
    marker = (ready_marker or "musicalbum").lower()
    pages: list[dict[str, str]] = []
    user_data_dir = tempfile.mkdtemp(prefix="browser-many-")
    driver = None

    _prepare_chromedriver()
    version_main = _detect_chrome_major()

    import undetected_chromedriver as uc

    timeout_seconds = max(timeout_seconds, 1)
    options = uc.ChromeOptions()
    options.add_argument("--no-first-run")
    options.add_argument("--disable-extensions")
    options.add_argument("--lang=en-US")

    try:
        driver = uc.Chrome(
            options=options,
            headless=headless,
            use_subprocess=False,
            user_data_dir=user_data_dir,
            version_main=version_main,
        )
        try:
            driver.set_page_load_timeout(timeout_seconds)
        except Exception:
            pass

        for url in urls:
            html = ""
            error = ""
            try:
                driver.get(url)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            if error:
                pages.append({"url": url, "html": "", "error": error})
                _write_pages(output_path, pages)
                continue
            deadline = time.time() + timeout_seconds
            while time.time() < deadline:
                time.sleep(0.6)
                try:
                    html = driver.page_source or ""
                except Exception:
                    html = ""
                if marker in html.lower():
                    break
            pages.append({"url": url, "html": html, "error": error})
            _write_pages(output_path, pages)
    except Exception:
        error_text = traceback.format_exc()
        try:
            _write_pages(output_path, pages)
        except Exception:
            pass
        try:
            sys.stderr.write(error_text)
            sys.stderr.flush()
        except Exception:
            pass
    finally:
        try:
            if driver is not None:
                driver.quit()
        except Exception:
            pass
        _kill_orphan_chrome(user_data_dir)
        _remove_profile_dir(user_data_dir)
        os._exit(0)


def fetch_many_with_browser(
    urls: list[str],
    *,
    headless: bool,
    timeout_seconds: int,
    ready_marker: str = "musicalbum",
) -> list[dict[str, str]]:
    if not urls:
        return []
    timeout_seconds = max(timeout_seconds, 1)
    with tempfile.TemporaryDirectory() as temp_dir:
        urls_path = os.path.join(temp_dir, "urls.json")
        output_path = os.path.join(temp_dir, "pages.json")
        with open(urls_path, "w", encoding="utf-8") as file:
            json.dump(urls, file, ensure_ascii=False)
        command = [
            sys.executable,
            "-m",
            "src.browser_fetch_many",
            urls_path,
            output_path,
            "1" if headless else "0",
            str(timeout_seconds),
            ready_marker,
        ]
        try:
            completed = subprocess.run(
                command,
                timeout=timeout_seconds * len(urls) + 90,
                check=False,
                close_fds=False,
                capture_output=True,
                text=True,
            )
        except subprocess.TimeoutExpired:
            completed = None
        except Exception as exc:
            print(f"[browser_fetch_many] subprocess failed: {exc!r}", file=sys.stderr)
            return []

        if completed is not None and completed.returncode != 0:
            tail = (completed.stderr or "").strip()[-1200:]
            print(
                f"[browser_fetch_many] worker exited with {completed.returncode}: {tail}",
                file=sys.stderr,
            )
        if not os.path.exists(output_path):
            return []
        try:
            with open(output_path, "r", encoding="utf-8") as file:
                payload = json.load(file)
        except Exception:
            return []
        return payload if isinstance(payload, list) else []


if __name__ == "__main__":
    urls_file, output_file, headless_flag, timeout_value, marker = sys.argv[1:6]
    with open(urls_file, "r", encoding="utf-8") as file:
        url_list = json.load(file)
    _worker(
        [str(url) for url in url_list],
        output_file,
        headless_flag == "1",
        int(timeout_value),
        marker,
    )

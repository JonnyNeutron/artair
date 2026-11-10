"""Run Artair in its own window instead of a browser tab.

This uses the webview that already ships with the operating system: WebView2
on Windows 10 and 11, WKWebView on macOS, WebKitGTK on Linux. No Chromium is
bundled and no browser is launched. The window is the program.

If no webview is available, Artair says so and falls back to opening a browser
rather than dying, because a working tool in the wrong window beats no tool.
"""

import sys
import threading


def available():
    try:
        import webview  # noqa: F401
        return True
    except Exception:
        return False


def missing_note():
    if sys.platform.startswith("win"):
        return ("Desktop window needs pywebview and the Microsoft Edge WebView2 "
                "runtime. Windows 11 has WebView2 already; on Windows 10 you may "
                "need the Evergreen Runtime from Microsoft. Install with: "
                "pip install pywebview")
    if sys.platform == "darwin":
        return "Desktop window needs pywebview. Install with: pip install pywebview"
    return ("Desktop window needs pywebview and WebKitGTK. On Debian or Ubuntu: "
            "sudo apt install python3-gi gir1.2-webkit2-4.1, then "
            "pip install pywebview")


def run(httpd, url, on_close=None):
    """Serve in a background thread and put the UI in a native window.

    Returns True if the window ran, False if the caller should fall back.
    """
    try:
        import webview
    except Exception:
        return False

    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    window = webview.create_window(
        "Artair", url,
        width=1280, height=820, min_size=(900, 600),
        background_color="#12201D",
        text_select=True,
    )

    def shutdown():
        if on_close:
            on_close()
        httpd.shutdown()

    window.events.closed += shutdown

    try:
        webview.start()
    except Exception as exc:
        print("The desktop window would not open (%s). Falling back to a "
              "browser." % exc)
        return False
    return True

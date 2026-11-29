import os
import sys
import tempfile
import threading
import time
import webview

def main():
    storage = os.path.join(tempfile.gettempdir(), 'AKVPN_WebView_Data')
    os.makedirs(storage, exist_ok=True)

    window = webview.create_window(
        title="Auto Korea VPN - Native Standalone Window",
        html="""<!DOCTYPE html>
        <html>
        <head><style>body { background: #0f172a; color: #38bdf8; font-family: sans-serif; padding: 20px; }</style></head>
        <body>
            <h1>Auto Korea VPN Standalone App</h1>
            <p>100% Native Desktop Window - Zero External Browser Tabs!</p>
        </body>
        </html>""",
        width=600,
        height=400
    )

    def close_timer():
        time.sleep(2)
        window.destroy()

    threading.Thread(target=close_timer, daemon=True).start()
    webview.start(storage_path=storage)
    print("SUCCESS: Native pywebview window initialized and closed cleanly!")

if __name__ == "__main__":
    main()

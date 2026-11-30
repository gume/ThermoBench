"""Screenshot service: renders a URL with headless chromium and returns a PNG.

  GET /shot?url=http://simulator:8080/&full=0   -> image/png
"""
import os

from flask import Flask, Response, request
from playwright.sync_api import sync_playwright

app = Flask(__name__)
PORT = int(os.environ.get("PORT", "8080"))


@app.get("/shot")
def shot():
    url = request.args.get("url", "http://simulator:8080/")
    full = request.args.get("full", "0") == "1"
    wait_ms = int(request.args.get("wait_ms", "1500"))  # let the dashboard poll render
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(url, wait_until="networkidle", timeout=45000)
        page.wait_for_timeout(wait_ms)
        png = page.screenshot(full_page=full, type="png")
        browser.close()
    return Response(png, mimetype="image/png")


@app.get("/healthz")
def healthz():
    return {"ok": True}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)

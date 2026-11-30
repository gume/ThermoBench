"""Screenshot service: renders a URL with headless chromium and returns a PNG.

  GET /shot?url=http://simulator:8080/&full=0[&width=1440&height=900][&wait_ms=1500]

`networkidle` is not usable here: the dashboard polls its API every second and a live
MQTT-backed page never goes idle. `load` plus a short wait is enough for the first poll.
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
    wait_ms = int(request.args.get("wait_ms", "2500"))  # let the dashboard poll render
    width = int(request.args.get("width", "1440"))
    height = int(request.args.get("height", "900"))
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        page.goto(url, wait_until="load", timeout=45000)
        page.wait_for_timeout(wait_ms)
        png = page.screenshot(full_page=full, type="png")
        browser.close()
    return Response(png, mimetype="image/png")


@app.get("/healthz")
def healthz():
    return {"ok": True}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)

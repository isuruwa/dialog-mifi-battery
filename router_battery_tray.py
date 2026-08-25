import time
import json
import re
import threading
import xml.etree.ElementTree as ET

import requests
from PIL import Image, ImageDraw, ImageFont
import pystray

ROUTER_IP = "192.168.0.1"
POLL_SECONDS = 30  # Refresh-time

ADMIN_USER = "admin"
ADMIN_PASS = "admin"

LOGIN_URL = f"http://{ROUTER_IP}/adminLogin"
DASHBOARD_URL = f"http://{ROUTER_IP}/jsonp_dashboard"

BASE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": f"http://{ROUTER_IP}/",
    "X-Requested-With": "XMLHttpRequest",
}

session = requests.Session()
session.headers.update(BASE_HEADERS)

_logged_in = False

VERBOSE = False 

def log(*args):
    if VERBOSE:
        print("[router-tray]", *args, flush=True)


def _unwrap_jsonp(text):
    text = text.strip().rstrip(";")
    m = re.match(r"^[A-Za-z0-9_$]+\((.*)\)$", text, re.DOTALL)
    return m.group(1) if m else text


def _parse_payload(inner):
    inner = inner.strip()

    parsed = None
    try:
        parsed = json.loads(inner)
    except Exception:
        parsed = None

    if isinstance(parsed, str):
        inner = parsed
        parsed = None
        try:
            parsed = json.loads(inner)
        except Exception:
            parsed = None

    if isinstance(parsed, dict):
        return parsed

    try:
        root = ET.fromstring(inner)
        return {child.tag: (child.text or "").strip() for child in root.iter()}
    except Exception:
        return {}


def login():
    global _logged_in
    log("=== login() starting ===")

    try:
        r0 = session.get(f"http://{ROUTER_IP}/", timeout=8)
        log(f"GET / -> status={r0.status_code}, cookies={session.cookies.get_dict()}")
    except Exception as e:
        log(f"GET / FAILED: {e!r}")

    login_param = json.dumps({"username": ADMIN_USER, "password": ADMIN_PASS})
    params = {
        "callback": "batteryTray",
        "loginparam": login_param,
        "_": str(int(time.time() * 1000)),
    }
    log(f"GET {LOGIN_URL} params={params}")
    try:
        r = session.get(LOGIN_URL, params=params, timeout=8)
        log(f"  -> status={r.status_code}")
        log(f"  -> headers={dict(r.headers)}")
        log(f"  -> cookies={session.cookies.get_dict()}")
        log(f"  -> body={r.text[:500]!r}")
    except Exception as e:
        log(f"  -> EXCEPTION: {e!r}")
        return False, str(e)

    if r.status_code != 200:
        return False, r.text

    payload = _parse_payload(_unwrap_jsonp(r.text))
    log(f"  -> parsed payload={payload}")

    got_cookie = bool(session.cookies.get_dict())
    looks_ok = not any(
        str(v).lower() in ("fail", "false", "error", "1")
        for k, v in payload.items()
        if "result" in k.lower() or "error" in k.lower()
    )
    if got_cookie or looks_ok:
        _logged_in = True
        return True, r.text

    return False, r.text


def fetch_status():
    global _logged_in
    if not _logged_in:
        ok, info = login()
        if not ok:
            return None, None, None, f"Login failed: {info[:200]}"

    params = {"callback": "batteryTray", "_": str(int(time.time() * 1000))}
    log(f"GET {DASHBOARD_URL} params={params}")
    try:
        r = session.get(DASHBOARD_URL, params=params, timeout=8)
        log(f"  -> status={r.status_code}")
        log(f"  -> body={r.text[:800]!r}")
        r.raise_for_status()
        data = _parse_payload(_unwrap_jsonp(r.text))
        log(f"  -> parsed data={data}")
    except Exception as e:
        log(f"  -> EXCEPTION: {e!r}")
        _logged_in = False
        return None, None, None, str(e)
    percent = None
    raw_percent = data.get("batteryPercent")
    if raw_percent not in (None, ""):
        try:
            percent = int(str(raw_percent).replace("%", "").strip())
        except ValueError:
            pass

    charging = None
    raw_charge = data.get("isCharge")
    if raw_charge is not None:
        charging = str(raw_charge).strip().lower() == "true"

    signal = data.get("strengthLevel")

    if percent is None:
        log(f"  -> could not find a percent field in: {data}")
        return None, charging, signal, f"Unexpected response: {data}"

    log(f"  -> parsed percent={percent} charging={charging} signal={signal}")
    return percent, charging, signal, None


def make_icon_image(percent, charging, error):
    W, H = 64, 64
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    if error:
        d.rounded_rectangle([2, 2, W - 2, H - 2], radius=14, fill=(120, 30, 30, 255))
        try:
            font = ImageFont.truetype("arialbd.ttf", 40)
        except Exception:
            font = ImageFont.load_default()
        bbox = d.textbbox((0, 0), "!", font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        d.text(((W - tw) / 2 - bbox[0], (H - th) / 2 - bbox[1]), "!",
               font=font, fill=(255, 255, 255, 255))
        return img

    if percent >= 60:
        bg = (30, 130, 60, 255)
    elif percent >= 25:
        bg = (170, 120, 20, 255)
    else:
        bg = (160, 40, 40, 255)

    d.rounded_rectangle([2, 2, W - 2, H - 2], radius=14, fill=bg)

    label = str(percent)
    try:
        size = 34 if len(label) <= 2 else 26
        font = ImageFont.truetype("arialbd.ttf", size)
    except Exception:
        font = ImageFont.load_default()
    bbox = d.textbbox((0, 0), label, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx, ty = (W - tw) / 2 - bbox[0], (H - th) / 2 - bbox[1] - 3
    d.text((tx, ty), label, font=font, fill=(255, 255, 255, 255))

    if charging:
        # Small lightning bolt badge in the corner.
        d.polygon([(48, 4), (40, 20), (47, 20), (42, 34), (56, 16), (49, 16)],
                   fill=(255, 240, 100, 255))

    return img


class BatteryTray:
    ERROR_POLL_SECONDS = 5  # check more frequently while disconnected, to reappear fast

    def __init__(self):
        self.percent = None
        self.charging = None
        self.signal = None
        self.error = None
        self.icon = pystray.Icon(
            "router_battery",
            make_icon_image(0, False, "starting"),
            "Router battery: checking...",
            menu=pystray.Menu(
                pystray.MenuItem("Refresh now", self.refresh_now),
                pystray.MenuItem("Quit", self.quit_app),
            ),
        )
        self.icon.visible = False  # stay hidden until we successfully reach the router

    def update_tooltip_and_icon(self):
        MAX_TITLE = 127  # Windows tray tooltip hard limit is 128 chars
        if self.error:
            # Not connected to the router's network -- hide instead of
            # showing a stale/error icon.
            log(f"Hiding tray icon (unreachable): {self.error}")
            self.icon.visible = False
        else:
            self.icon.icon = make_icon_image(self.percent, self.charging, None)
            status = "Charging" if self.charging else "On battery"
            sig = f" | Signal: {self.signal}" if self.signal is not None else ""
            self.icon.title = f"Router battery: {self.percent}% ({status}){sig}"[:MAX_TITLE]
            self.icon.visible = True

    def poll_loop(self):
        while True:
            self.percent, self.charging, self.signal, self.error = fetch_status()
            self.update_tooltip_and_icon()
            time.sleep(self.ERROR_POLL_SECONDS if self.error else POLL_SECONDS)

    def refresh_now(self, icon, item):
        self.percent, self.charging, self.signal, self.error = fetch_status()
        self.update_tooltip_and_icon()

    def quit_app(self, icon, item):
        icon.stop()

    def run(self):
        threading.Thread(target=self.poll_loop, daemon=True).start()
        self.icon.run()


if __name__ == "__main__":
    BatteryTray().run()
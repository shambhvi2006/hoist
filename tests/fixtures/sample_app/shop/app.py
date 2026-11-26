import os
from distutils.util import strtobool

from flask import Flask, current_app, request

app = Flask(__name__)

ENABLE_NEW_SEARCH = os.environ.get("ENABLE_NEW_SEARCH", "0") == "1"
MAINTENANCE_MODE = bool(strtobool(os.getenv("MAINTENANCE_MODE", "false")))
PORT = int(os.getenv("PORT", 8000))
STRIPE_API_KEY = os.getenv("STRIPE_API_KEY", "")
BETA_USER_IDS = [4821, 77, 1009]


@app.route("/search")
def search():
    if MAINTENANCE_MODE:
        return "down for maintenance", 503
    if ENABLE_NEW_SEARCH:
        return "new search"
    return "old search"


@app.route("/checkout")
def checkout():
    if app.config["FEATURE_NEW_CHECKOUT"]:
        return "new checkout"
    return "old checkout"


@app.route("/home")
def home():
    user = request.user
    banner = current_app.config.get("BANNER_TEXT") if app.config["SHOW_PROMO_BANNER"] else ""
    beta = user.id in BETA_USER_IDS
    vip = request.user.email in ["ceo@example.com", "cto@example.com"]
    admin = user.role in ["admin", "staff"]
    return f"{banner} {beta} {vip} {admin}"


def upload_limit_bytes():
    return app.config["MAX_UPLOAD_MB"] * 1024 * 1024

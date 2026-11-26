import os

from shop.app import ENABLE_NEW_SEARCH


def recommendations():
    algo = os.getenv("RECS_ALGO", "v1")
    return f"{algo} {ENABLE_NEW_SEARCH}"

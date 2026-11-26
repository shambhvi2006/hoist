import os


class Config:
    SECRET_KEY = os.environ["SECRET_KEY"]
    DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///dev.db")
    DEBUG = False
    FEATURE_NEW_CHECKOUT = os.getenv("FEATURE_NEW_CHECKOUT", "false").lower() == "true"
    MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", 50))
    SHOW_PROMO_BANNER = True
    BANNER_TEXT = "Welcome to the shop"


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    SHOW_PROMO_BANNER = False
    BANNER_TEXT = "Free shipping this week"


class TestingConfig(Config):
    SHOW_PROMO_BANNER = True

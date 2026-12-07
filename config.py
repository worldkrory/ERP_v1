
import os

from dotenv import load_dotenv

load_dotenv()

PSYCOPG_DIALECT = "postgresql+psycopg://"


def normalize_database_url(url):
    
    if url.startswith("postgres://"):
        return url.replace("postgres://", PSYCOPG_DIALECT, 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", PSYCOPG_DIALECT, 1)
    return url


def get_database_url(*var_names):
    
    for name in var_names:
        url = os.getenv(name)
        if url:
            return normalize_database_url(url)
    raise RuntimeError(
        "No hay base de datos configurada. Variables consultadas: "
        + ", ".join(var_names)
    )

def csv_ints(value: str | None) -> tuple[int, ...]:
    """Convertir una variable CSV de IDs en tupla de enteros.

    Ejemplo:
    STOREFRONT_STOCK_LOCATION_IDS=22,23
    se convierte en:
    (22, 23)
    """

    if not value:
        return ()

    return tuple(
        int(item.strip())
        for item in value.split(",")
        if item.strip()
    )


class Config:
    
    DATABASE_URL_VARS = ("DATABASE_URL",)

    SECRET_KEY = os.getenv("SECRET_KEY")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024
    # pool_pre_ping evita errores por conexiones cerradas por el servidor,
    # muy comunes en Heroku Postgres tras periodos de inactividad.
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # Zona horaria y moneda operativa del negocio.
    APP_TIMEZONE = "America/Bogota"
    APP_CURRENCY = "COP"

    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
    CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME")
    CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY")
    CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET")
    CLOUDINARY_FOLDER = os.getenv("CLOUDINARY_FOLDER", "densa-niebla/comprobantes")

    # Configuración específica para la tienda pública.
    # No contiene precios ni stock: solo define qué ubicaciones son despachables.
    STOREFRONT_STOCK_LOCATION_IDS = csv_ints(
        os.getenv("STOREFRONT_STOCK_LOCATION_IDS")
    )

    # Mientras no exista canal WEB en el enum de PriceList, RETAIL será la tarifa pública.
    STOREFRONT_PRICE_CHANNEL = os.getenv(
        "STOREFRONT_PRICE_CHANNEL",
        "RETAIL",
    ).strip().upper()

    STOREFRONT_FREE_SHIPPING_THRESHOLD_COP = int(
        os.getenv("STOREFRONT_FREE_SHIPPING_THRESHOLD_COP", "85000")
    )

    WEB_EVENT_HASH_SECRET = os.getenv("WEB_EVENT_HASH_SECRET")
    TRUST_PROXY_HEADERS = (
    os.getenv("TRUST_PROXY_HEADERS", "false").strip().lower() == "true"
    )

    RAFFLE_CODE = os.getenv("RAFFLE_CODE", "V60-CASTILLO-2026")
    RAFFLE_NAME = os.getenv("RAFFLE_NAME", "Gran Sorteo Densa Niebla")
    RAFFLE_ACTIVE = os.getenv("RAFFLE_ACTIVE", "true").strip().lower() == "true"
    MAQUILA_DELIVERY_ENABLED = (os.getenv("MAQUILA_DELIVERY_ENABLED", "false").strip().lower() == "true")
    RAFFLE_STARTS_AT = os.getenv("RAFFLE_STARTS_AT")   # ISO, ej. 2026-10-18T00:00:00-05:00
    RAFFLE_ENDS_AT = os.getenv("RAFFLE_ENDS_AT")       # ISO. SIN ESTE VALOR EL SORTEO NO CIERRA NUNCA
    RAFFLE_PRIVACY_URL = os.getenv("RAFFLE_PRIVACY_URL")
    RAFFLE_TERMS_URL = os.getenv("RAFFLE_TERMS_URL")

    STOREFRONT_DEFAULT_BAG_G = 340
    STOREFRONT_BAG_TARE_G = 30    # empaque por bolsa
    STOREFRONT_BOX_TARE_G = 150   # caja o sobre de despacho


    # Solo excepciones. Las bodegas con dirección y municipio se resuelven solas.
    STOREFRONT_LOCATION_DANE = {
        "INV_MAN": "17001000",
        "INUSUAL": "17001000",  # Manizales
        "SOUL":    "17001000",  # Manizales
    }

    SHIPPING_MIN_UNITS = 2        # cotiza como si el pedido llevara al menos 2 unidades
    SHIPPING_MIN_CHARGE_COP = 0   # piso del envío al cliente; ej. 22000

    @classmethod
    def init_app(cls, app):
        app.config["SQLALCHEMY_DATABASE_URI"] = get_database_url(*cls.DATABASE_URL_VARS)


class DevelopmentConfig(Config):
    """Base local. Aquí se generan y prueban las migraciones."""

    DATABASE_URL_VARS = ("DEV_DATABASE_URL",)

    DEBUG = True
    SECRET_KEY = os.getenv("SECRET_KEY", "clave-solo-para-desarrollo-local")
    SQLALCHEMY_ECHO = os.getenv("SQLALCHEMY_ECHO", "0") == "1"


class TestingConfig(Config):
    """Base de pruebas. Se crea y destruye en cada corrida de tests."""

    DATABASE_URL_VARS = ("TEST_DATABASE_URL", "DEV_DATABASE_URL")

    TESTING = True
    WTF_CSRF_ENABLED = False
    SECRET_KEY = "clave-solo-para-tests"


class ProductionConfig(Config):
    """Heroku. La URL solo puede venir de Config Vars."""

    DATABASE_URL_VARS = ("DATABASE_URL",)

    DEBUG = False
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PREFERRED_URL_SCHEME = "https"

    @classmethod
    def init_app(cls, app):
        super().init_app(app)
        if not app.config.get("SECRET_KEY"):
            raise RuntimeError(
                "SECRET_KEY es obligatoria en produccion. "
                "Definela en Heroku Config Vars."
            )


config_by_name = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}



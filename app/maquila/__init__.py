from flask import Blueprint
maquila_bp = Blueprint("maquila", __name__)
from app.maquila import routes
from app.maquila import repack_routes  # noqa: E402, F401
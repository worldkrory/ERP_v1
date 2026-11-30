from flask import Flask, jsonify, render_template, redirect, url_for, request
import os
from config import config_by_name
from app.extensions import db, migrate, login_manager
from app.parties import parties_admin_bp, parties_bp
from app.sales import sales_admin_bp, sales_bp
from app.purchases import purchases_admin_bp, purchases_bp
from app.auth import auth_bp
from app.seed import register_seed_commands
from app.production import production_bp
from app.storefront import storefront_bp
from app.raffle import raffle_bp
from app.inventory import inventory_admin_bp
from app.catalog import catalog_bp
from app.lot_reports import lot_reports_bp


from app.parties.field_editor import parties_editor_bp

from app.microlote_gallery import bourbon_gallery_bp, render_bourbon_gallery


from app import models

from app.maquila import maquila_bp

from app.services.web_visit_service import (
    build_web_visit_event,
    notify_web_visit_safely,
    should_notify_visit,
)




def create_app(config_name=None):

    config_name = config_name or os.getenv("FLASK_CONFIG", "development")

    if config_name not in config_by_name:
        raise RuntimeError(
            f"FLASK_CONFIG='{config_name}' no es valido. "
            f"Opciones: {', '.join(config_by_name)}"
        )

    config_class = config_by_name[config_name]

    app = Flask(__name__)
    app.config.from_object(config_class)
    config_class.init_app(app)

    db.init_app(app)
    
    migrate.init_app(app, db, compare_type=True)
    login_manager.init_app(app)

    from app import models  # noqa: F401

    register_blueprints(app)
    register_seed_commands(app)

    @app.template_filter("cop")
    def format_cop(value):
        """Formatear valores monetarios para Colombia."""

        if value is None:
            return "Consultar"

        return f"$ {value:,.0f}".replace(",", ".")

    @app.get("/health")
    def health():
        """Endpoint de verificación: confirma entorno y conexión a la base."""
        try:
            db.session.execute(db.text("SELECT 1"))
            database = "ok"
        except Exception:  # pragma: no cover
            database = "error"
        return jsonify(status="ok", env=config_name, database=database)
    
    @app.route('/')
    def index():
        """Ruta principal: redirige a login o al dashboard."""
        from flask_login import current_user
        
        #if current_user.is_authenticated:
            #return redirect(url_for("sales_admin.sales_admin_page"))
        #return redirect(url_for("auth.login"))
        return redirect(url_for("storefront.collection"))
        #return render_template('storefront/collection.html')

    @app.route('/invoice')
    def invoice():
        """Ruta principal: redirige a login o al dashboard."""
        from flask_login import current_user

        company = {
            'nit': '900.123.456-7',
            'name': 'Mi Empresa S.A.S.'
        }
        
        #return redirect(url_for("auth.login"))
        return render_template('invoice.html',  company=company, )
        #return render_template('storefront/collection.html')

    @app.route('/microlote/bourbon-rosado')
    def bourbon_rosado():

        event = build_web_visit_event(
        request,
        page_name="Microlote Bourbon Rosado · Guavatá, Santander",
        )

        if should_notify_visit(event):
            notify_web_visit_safely(event)

        return render_bourbon_gallery()
        #return render_template('microlote_bourbon_rosado.html')



    @app.route('/microlote/castillo')
    def castillo():

        event = build_web_visit_event(
        request,
        page_name="Origen Castillo · Guavatá, Santander",
        )

        if should_notify_visit(event):
            notify_web_visit_safely(event)

        return render_template('castillo.html')

    
    
    return app

def register_blueprints(app):
    """Registro centralizado de blueprints por dominio.

    Se irán activando conforme se construya cada módulo:
    auth, dashboard, parties, products, sales, inventory,
    production, finance, expenses, invoices.
    """
    app.register_blueprint(auth_bp)
    app.register_blueprint(sales_bp)
    app.register_blueprint(sales_admin_bp)
    app.register_blueprint(parties_bp)
    app.register_blueprint(parties_admin_bp)
    app.register_blueprint(parties_editor_bp)
    app.register_blueprint(purchases_bp)
    app.register_blueprint(purchases_admin_bp)
    app.register_blueprint(production_bp)
    app.register_blueprint(storefront_bp)
    app.register_blueprint(raffle_bp)
    app.register_blueprint(inventory_admin_bp)
    app.register_blueprint(bourbon_gallery_bp)
    app.register_blueprint(lot_reports_bp)
    app.register_blueprint(maquila_bp)
    app.register_blueprint(catalog_bp)
    return app
import os
from datetime import datetime, timedelta
from flask import Flask
from extensions import db
from models import Product


def create_app():
    app = Flask(__name__)
    app.secret_key = os.environ.get("SECRET_KEY", "vicedomini-dtt-secret-key-2026")
    app.permanent_session_lifetime = timedelta(days=30)

    # Render PostgreSQL compatibility fix
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable is missing!")

    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)

    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    # Admin credentials via Render environment variables
    app.config["ADMIN_PHONE"] = os.environ.get("ADMIN_PHONE", "3330000000")
    app.config["ADMIN_PASSWORD"] = os.environ.get("ADMIN_PASSWORD", "vicedomini2026")
    app.config["ADMIN_NAME"] = os.environ.get("ADMIN_NAME", "Admin Caseificio")

    db.init_app(app)

    # European Date Filter (YYYY-MM-DD -> dd.mm.yyyy)
    @app.template_filter("euro_date")
    def euro_date(date_str):
        if not date_str:
            return ""
        try:
            return datetime.strptime(str(date_str).strip(), "%Y-%m-%d").strftime("%d.%m.%Y")
        except ValueError:
            return date_str

    from routes import main_bp
    app.register_blueprint(main_bp)

    with app.app_context():
        db.create_all()
        if Product.query.count() == 0:
            db.session.add_all([
                Product(name="Fior di Latte", price_ristorante=8.50, price_alimentari=9.00, price_special=8.00, dtt_group="G1"),
                Product(name="Provola", price_ristorante=8.50, price_alimentari=9.00, price_special=8.00, dtt_group="G1"),
                Product(name="Ricotta", price_ristorante=4.50, price_alimentari=5.00, price_special=4.00, dtt_group="G2"),
            ])
            db.session.commit()

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)

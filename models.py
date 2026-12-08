from extensions import db


class Client(db.Model):
    __tablename__ = 'clients'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(30), nullable=True)
    address = db.Column(db.String(250), nullable=False, default="")
    category = db.Column(db.String(30), nullable=False, default="Ristorante")  # Ristorante, Alimentari, Special

    deliveries = db.relationship('DeliveryLog', backref='client', lazy=True, cascade="all, delete-orphan")


class Product(db.Model):
    __tablename__ = 'products'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    # Global prices per Kg for each business category
    price_ristorante = db.Column(db.Float, nullable=False, default=0.0)
    price_alimentari = db.Column(db.Float, nullable=False, default=0.0)
    price_special = db.Column(db.Float, nullable=False, default=0.0)
    # Maps product to DTT column: 'G1' (Fior di Latte / Provola) or 'G2' (Ricotta)
    dtt_group = db.Column(db.String(10), nullable=False, default="G1")
    available = db.Column(db.Boolean, default=True)

    def get_price_for_category(self, category):
        cat = str(category or "").strip().lower()
        if cat == "ristorante":
            return self.price_ristorante
        if cat == "alimentari":
            return self.price_alimentari
        if cat == "special":
            return self.price_special
        return self.price_ristorante


class DeliveryLog(db.Model):
    __tablename__ = 'delivery_logs'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    code = db.Column(db.String(30), unique=True, nullable=False)
    client_id = db.Column(db.Integer, db.ForeignKey('clients.id'), nullable=False)
    date = db.Column(db.String(20), nullable=False)  # Stored as YYYY-MM-DD
    status = db.Column(db.String(20), default="Consegnato", nullable=False)
    payment_status = db.Column(db.String(20), default="Da Saldare", nullable=False)  # Da Saldare / Saldato
    total_real_amount = db.Column(db.Float, default=0.0, nullable=False)  # Calculated strictly from real_kg
    notes = db.Column(db.String(250), nullable=True)

    items = db.relationship('DeliveryItem', backref='delivery', lazy=True, cascade="all, delete-orphan")


class DeliveryItem(db.Model):
    __tablename__ = 'delivery_items'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    delivery_id = db.Column(db.Integer, db.ForeignKey('delivery_logs.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False)
    product_name = db.Column(db.String(80), nullable=False)
    dtt_group = db.Column(db.String(10), nullable=False, default="G1")
    real_kg = db.Column(db.Float, nullable=False, default=0.0)   # Actual delivered weight (for billing)
    dtt_kg = db.Column(db.Float, nullable=False, default=0.0)    # Official declared weight (for DTT form)
    unit_price = db.Column(db.Float, nullable=False, default=0.0)
    line_total = db.Column(db.Float, nullable=False, default=0.0)  # real_kg * unit_price
